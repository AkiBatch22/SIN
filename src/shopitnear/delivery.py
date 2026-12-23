import json
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from shopitnear.models import (
    DeliveryAttempt,
    DeliveryRun,
    DeliveryWindow,
    Household,
    Order,
    OrderAdjustment,
    OrderLine,
    OrderSource,
    OrderState,
    Product,
)
from shopitnear.orders import OrderError, contact_details, price_basket, utc_now


def queue(db: Session, store_id: int, now: datetime) -> tuple[list[Order], list[DeliveryRun]]:
    requests = list(
        db.scalars(
            select(Order)
            .join(DeliveryWindow)
            .where(
                Order.store_id == store_id,
                Order.state == OrderState.REQUESTED,
                DeliveryWindow.starts_at > now,
            )
            .order_by(Order.placed_at)
        )
    )
    runs = list(
        db.scalars(
            select(DeliveryRun)
            .join(DeliveryWindow)
            .where(DeliveryWindow.store_id == store_id)
            .order_by(DeliveryWindow.starts_at.desc())
            .limit(10)
        )
    )
    return requests, runs


def run_attempts(db: Session, run_id: int) -> list[DeliveryAttempt]:
    return list(
        db.scalars(
            select(DeliveryAttempt)
            .join(Order)
            .join(Household)
            .where(DeliveryAttempt.run_id == run_id)
            .order_by(Household.tower, Household.flat, Order.placed_at)
        )
    )


def lock_windows(db: Session, store_id: int, window_ids: set[int]) -> dict[int, DeliveryWindow]:
    return {
        window.id: window
        for window in db.scalars(
            select(DeliveryWindow)
            .where(DeliveryWindow.id.in_(window_ids), DeliveryWindow.store_id == store_id)
            .order_by(DeliveryWindow.id)
            .with_for_update()
        )
    }


def assign_run(db: Session, order: Order, window: DeliveryWindow) -> None:
    run = db.scalar(select(DeliveryRun).where(DeliveryRun.window_id == window.id))
    if run is None:
        run = DeliveryRun(window_id=window.id)
        db.add(run)
        db.flush()
    db.add(DeliveryAttempt(run_id=run.id, order_id=order.id))


def log_manual_order(
    db: Session,
    store_id: int,
    *,
    source: str,
    tower: str,
    flat: str,
    shopping_list: str,
    resident_name: str,
    mobile: str,
    submission_id: UUID,
    window_id: int,
    clock=utc_now,
) -> None:
    tower = " ".join(tower.split()).title()
    flat = flat.strip().upper()
    shopping_list = shopping_list.strip()
    name = resident_name.strip()
    mobile = mobile.strip()
    if source not in (OrderSource.INTERCOM, OrderSource.WHATSAPP):
        raise OrderError("Choose Intercom or WhatsApp.", 422)
    if not 1 <= len(tower) <= 60 or not 1 <= len(flat) <= 30 or not 1 <= len(shopping_list) <= 1000:
        raise OrderError("Enter a tower, flat, and shopping list of up to 1,000 characters.", 422)
    if len(name) > 80:
        raise OrderError("Enter a name using up to 80 characters.", 422)
    if mobile:
        _, mobile = contact_details(name or "Resident", mobile)
    db.execute(
        insert(Household)
        .values(store_id=store_id, tower=tower, flat=flat)
        .on_conflict_do_nothing(index_elements=["store_id", "tower", "flat"])
    )
    household_id = db.scalar(
        select(Household.id)
        .where(Household.store_id == store_id, Household.tower == tower, Household.flat == flat)
        .with_for_update()
    )
    assert household_id is not None
    digest = sha256(
        json.dumps([source, window_id, name, mobile, shopping_list]).encode()
    ).hexdigest()
    existing = db.scalar(
        select(Order).where(
            Order.household_id == household_id, Order.submission_id == submission_id
        )
    )
    if existing:
        if existing.submission_digest != digest:
            raise OrderError("This entry was already used for a different order.")
        return

    window = lock_windows(db, store_id, {window_id}).get(window_id)
    now = clock()
    if not window or window.starts_at <= now or not window.accepting_orders:
        raise OrderError("That delivery window is unavailable. Choose another window.")
    order = Order(
        household_id=household_id,
        store_id=store_id,
        window_id=window_id,
        submission_id=submission_id,
        submission_digest=digest,
        resident_name=name,
        mobile=mobile,
        source=source,
        shopping_list=shopping_list,
        state=OrderState.CONFIRMED,
        subtotal_paise=0,
        fee_paise=0,
        placed_at=now,
        confirmed_at=now,
    )
    db.add(order)
    db.flush()
    assign_run(db, order, window)


def missed_query():
    return (
        select(DeliveryAttempt)
        .join(Order)
        .join(DeliveryRun, DeliveryRun.id == DeliveryAttempt.run_id)
        .where(
            DeliveryAttempt.missed_at.is_not(None),
            Order.state == OrderState.CONFIRMED,
            Order.window_id == DeliveryRun.window_id,
        )
    )


def missed_orders(db: Session, store_id: int) -> list[DeliveryAttempt]:
    return list(
        db.scalars(
            missed_query().where(Order.store_id == store_id).order_by(DeliveryAttempt.missed_at)
        )
    )


def order_has_missed_drop(db: Session, order_id: UUID) -> bool:
    return db.scalar(missed_query().where(Order.id == order_id).limit(1)) is not None


def staff_order(db: Session, store_id: int, order_id: UUID) -> Order:
    order = db.scalar(select(Order).where(Order.id == order_id, Order.store_id == store_id))
    if order is None:
        raise OrderError("That order was not found.", 404)
    return order


def order_snapshot(order: Order) -> dict:
    return {
        "window": [
            order.window_id,
            order.window.starts_at.isoformat(),
            order.window.ends_at.isoformat(),
        ],
        "fee": order.fee_paise,
        "lines": sorted(
            [
                [line.product_id, line.quantity, line.unit_price_paise, line.name, line.unit]
                for line in order.lines
            ]
        ),
    }


def revision_snapshot(
    db: Session,
    order: Order,
    window: DeliveryWindow,
    items: dict[int, int],
    *,
    now: datetime,
    lock: bool = False,
) -> dict:
    if order.state != OrderState.REQUESTED or order.window.starts_at <= now:
        raise OrderError("The request can no longer be confirmed.")
    if (
        window.store_id != order.store_id
        or window.starts_at <= now
        or (window.id != order.window_id and not window.accepting_orders)
    ):
        raise OrderError("That delivery window is unavailable. Choose another window.")
    if not items or any(not 1 <= quantity <= 20 for quantity in items.values()):
        raise OrderError("Choose at least one item. You can request up to 20 of each.", 422)
    basket = price_basket(db, order.store, items, window, lock=lock)
    if basket.items != items:
        raise OrderError("An item is unavailable. Remove or replace it before confirming.")
    original = {line.product_id: line for line in order.lines}
    lines = []
    for product in basket.products:
        source = original.get(product.id)
        price = source.unit_price_paise if source else product.price_paise
        name = source.name if source else product.name
        unit = source.unit if source else product.unit
        lines.append([product.id, items[product.id], price, name, unit])
    return {
        "window": [window.id, window.starts_at.isoformat(), window.ends_at.isoformat()],
        "fee": order.fee_paise,
        "lines": lines,
    }


def confirm_order(
    db: Session,
    store_id: int,
    order_id: UUID,
    clock=utc_now,
    *,
    staff_id: int | None = None,
    review: dict | None = None,
) -> None:
    original_window_id = db.scalar(
        select(Order.window_id).where(Order.id == order_id, Order.store_id == store_id)
    )
    if original_window_id is None:
        raise OrderError("That order was not found.", 404)
    window_ids = {original_window_id}
    if review:
        window_ids.add(review["revised"]["window"][0])
    # Always lock windows in ID order before locking the order.
    windows = lock_windows(db, store_id, window_ids)
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.store_id == store_id).with_for_update()
    )
    if order is None:
        raise OrderError("That order was not found.", 404)
    if order.state in (OrderState.CONFIRMED, OrderState.DELIVERED):
        if review:
            final = order.adjustment.revised if order.adjustment else order_snapshot(order)
            if final != review["revised"]:
                raise OrderError("This order was already confirmed with different details.")
        return
    window = windows.get(order.window_id)
    now = clock()
    if order.state != OrderState.REQUESTED or not window or window.starts_at <= now:
        raise OrderError("The request can no longer be confirmed.")

    if review:
        assert staff_id is not None
        original = order_snapshot(order)
        if original != review["original"]:
            raise OrderError("The request changed. Open it again to review the latest details.")
        target = windows.get(review["revised"]["window"][0])
        if target is None:
            raise OrderError("That delivery window is unavailable. Choose another window.")
        items = {line[0]: line[1] for line in review["revised"]["lines"]}
        revised = revision_snapshot(db, order, target, items, now=now, lock=True)
        if revised != review["revised"]:
            raise OrderError(
                "The price or window changed. Review the adjustment with the resident again."
            )
        if min(window.starts_at, target.starts_at) <= clock():
            raise OrderError(
                "The delivery window has started. The request can no longer be confirmed."
            )
        if original != revised:
            order.lines.clear()
            db.flush()
            order.lines.extend(
                OrderLine(
                    product_id=line[0],
                    quantity=line[1],
                    unit_price_paise=line[2],
                    name=line[3],
                    unit=line[4],
                )
                for line in revised["lines"]
            )
            order.subtotal_paise = sum(line[1] * line[2] for line in revised["lines"])
            order.window = target
            order.adjustment = OrderAdjustment(
                staff_id=staff_id, agreed_at=clock(), original=original, revised=revised
            )
        window = target
    else:
        item_ids = {line.product_id for line in order.lines}
        available = set(
            db.scalars(
                select(Product.id)
                .where(Product.id.in_(item_ids), Product.store_id == store_id, Product.available)
                .order_by(Product.id)
                .with_for_update(read=True)
            )
        )
        if item_ids != available:
            raise OrderError(
                "An item is unavailable. Use Edit and confirm to review changes with the resident."
            )
        if window.starts_at <= clock():
            raise OrderError("The request can no longer be confirmed.")
    assign_run(db, order, window)
    order.state = OrderState.CONFIRMED
    order.confirmed_at = clock()


def close_run(
    db: Session,
    store_id: int,
    run_id: int,
    clock=utc_now,
    *,
    missed_order_ids: set[UUID] | None = None,
) -> None:
    window = db.scalar(
        select(DeliveryWindow)
        .join(DeliveryRun)
        .where(DeliveryRun.id == run_id, DeliveryWindow.store_id == store_id)
        .with_for_update(of=DeliveryWindow)
    )
    if not window:
        raise OrderError("That delivery run was not found.", 404)
    run = db.get(DeliveryRun, run_id)
    if run is None:
        raise OrderError("That delivery run was not found.", 404)
    missed_order_ids = missed_order_ids or set()
    now = clock()
    if window.starts_at > now:
        raise OrderError("Close this run after its delivery window starts.")
    attempts = list(db.scalars(select(DeliveryAttempt).where(DeliveryAttempt.run_id == run.id)))
    if not attempts:
        raise OrderError("This run has no confirmed orders.")
    if not missed_order_ids.issubset({attempt.order_id for attempt in attempts}):
        raise OrderError("A selected order does not belong to this delivery run.", 422)
    if run.closed_at:
        previously_missed = {attempt.order_id for attempt in attempts if attempt.missed_at}
        if previously_missed != missed_order_ids:
            raise OrderError(
                "This run was already closed with a different set of missed deliveries."
            )
        return
    for attempt in attempts:
        if attempt.order_id in missed_order_ids:
            attempt.missed_at = now
        else:
            attempt.delivered_at = now
            attempt.order.state = OrderState.DELIVERED
            attempt.order.delivered_at = now
    run.closed_at = now


def resolve_missed(
    db: Session, store_id: int, attempt_id: int, *, target_id: int | None, clock=utc_now
) -> None:
    source = db.execute(
        select(DeliveryAttempt.order_id, DeliveryRun.window_id)
        .select_from(DeliveryAttempt)
        .join(DeliveryRun, DeliveryRun.id == DeliveryAttempt.run_id)
        .join(Order, Order.id == DeliveryAttempt.order_id)
        .where(
            DeliveryAttempt.id == attempt_id,
            DeliveryAttempt.missed_at.is_not(None),
            Order.store_id == store_id,
        )
    ).one_or_none()
    if source is None:
        raise OrderError("That missed delivery was not found.", 404)
    order_id, original_id = source
    windows = lock_windows(
        db, store_id, {original_id} if target_id is None else {original_id, target_id}
    )
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.store_id == store_id).with_for_update()
    )
    assert order is not None
    if order.state == OrderState.CONFIRMED and order.window_id == original_id:
        if target_id is None:
            order.state = OrderState.CANCELLED
            return
        target = windows.get(target_id)
        if not target or target.starts_at <= clock() or not target.accepting_orders:
            raise OrderError("That delivery window is unavailable. Choose another window.")
        order.window_id = target.id
        assign_run(db, order, target)
        return
    if target_id is None and order.state == OrderState.CANCELLED and order.window_id == original_id:
        return
    if target_id == order.window_id and order.state in (OrderState.CONFIRMED, OrderState.DELIVERED):
        return
    raise OrderError("This missed delivery has already been resolved.")
