import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from shopitnear.models import (
    DeliveryWindow,
    Household,
    Order,
    OrderLine,
    OrderState,
    Product,
    Store,
)


class OrderError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class ContactError(OrderError):
    def __init__(self, fields: dict[str, str]):
        super().__init__("Check your contact details.", 422)
        self.fields = fields


class QuoteChanged(OrderError):
    def __init__(self, reasons: list[str], removed: list[str] | None = None):
        super().__init__("Review the updated basket before requesting your order.")
        self.reasons = reasons
        self.removed = removed or []


def window_snapshot(window: DeliveryWindow) -> list[int | str]:
    return [window.id, window.starts_at.isoformat(), window.ends_at.isoformat()]


@dataclass
class Basket:
    items: dict[int, int]
    products: list[Product]
    window: DeliveryWindow | None
    fee_paise: int
    minimum_paise: int

    @property
    def subtotal_paise(self) -> int:
        return sum(product.price_paise * self.items[product.id] for product in self.products)

    def snapshot(self) -> dict:
        return {
            "window": window_snapshot(self.window) if self.window else None,
            "lines": [
                [p.id, self.items[p.id], p.price_paise, p.name, p.unit] for p in self.products
            ],
            "fee": self.fee_paise,
            "minimum": self.minimum_paise,
        }


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def upcoming_windows(
    db: Session, store_id: int, now: datetime, *, limit: int = 30
) -> list[DeliveryWindow]:
    return list(
        db.scalars(
            select(DeliveryWindow)
            .where(
                DeliveryWindow.store_id == store_id,
                DeliveryWindow.starts_at > now,
                DeliveryWindow.accepting_orders,
            )
            .order_by(DeliveryWindow.starts_at)
            .limit(limit)
        )
    )


def next_window(db: Session, store_id: int, now: datetime) -> DeliveryWindow | None:
    return next(iter(upcoming_windows(db, store_id, now, limit=1)), None)


def effective_status(order: Order, now: datetime) -> str:
    if order.state == OrderState.REQUESTED and now >= order.window.starts_at:
        return OrderState.CANCELLED
    return order.state


def price_basket(
    db: Session,
    store: Store,
    items: dict[int, int],
    window: DeliveryWindow | None,
    *,
    lock: bool = False,
) -> Basket:
    query = (
        select(Product)
        .where(Product.store_id == store.id, Product.id.in_(items), Product.available)
        .order_by(Product.id)
    )
    if lock:
        query = query.with_for_update(read=True)
    products = list(db.scalars(query))
    return Basket(
        {p.id: items[p.id] for p in products},
        products,
        window,
        store.fee_paise,
        store.minimum_paise,
    )


def contact_details(resident_name: str, mobile: str) -> tuple[str, str]:
    name = resident_name.strip()
    mobile = re.sub(r"[\s-]", "", mobile)
    if mobile.startswith("+91"):
        mobile = mobile[3:]
    errors = {}
    if not 1 <= len(name) <= 80:
        errors["resident_name"] = "Enter your name using 1 to 80 characters."
    if not re.fullmatch(r"[6-9][0-9]{9}", mobile):
        errors["mobile"] = "Enter a valid 10-digit Indian mobile number."
    if errors:
        raise ContactError(errors)
    return name, mobile


def quote_changes(previous: dict, current: dict) -> tuple[list[str], list[str]]:
    reasons = []
    if current["window"] != previous["window"]:
        reasons.append("The delivery window changed.")
    if current["fee"] != previous["fee"] or current["minimum"] != previous["minimum"]:
        reasons.append("The delivery fee or minimum order changed.")
    current_ids = {line[0] for line in current["lines"]}
    removed = [line[3] for line in previous["lines"] if line[0] not in current_ids]
    if removed:
        reasons.append("Some items are no longer available and were removed.")
    if current["lines"] != [line for line in previous["lines"] if line[0] in current_ids]:
        reasons.append("An item’s price or details changed.")
    return reasons, removed


def submit_order(
    db: Session,
    *,
    household: Household,
    window_id: int,
    submission_id: UUID,
    resident_name: str,
    mobile: str,
    items: dict[int, int],
    reviewed_quote: dict,
    clock=utc_now,
) -> Order:
    name, mobile = contact_details(resident_name, mobile)
    if not items or any(not 1 <= quantity <= 20 for quantity in items.values()):
        raise OrderError("Choose at least one item. You can request up to 20 of each.", 422)

    digest = sha256(
        json.dumps([window_id, name, mobile, sorted(items.items())]).encode()
    ).hexdigest()
    # Serialize retries for this household, including a retry with a different window.
    db.execute(select(Household.id).where(Household.id == household.id).with_for_update())
    existing = db.scalar(
        select(Order).where(
            Order.household_id == household.id, Order.submission_id == submission_id
        )
    )
    if existing:
        if existing.submission_digest != digest:
            raise OrderError("This request was already used for a different basket.")
        return existing

    window = db.scalar(
        select(DeliveryWindow)
        .where(DeliveryWindow.id == window_id, DeliveryWindow.store_id == household.store_id)
        .with_for_update()
    )
    now = clock()
    if not window or window.starts_at <= now:
        raise QuoteChanged(["The selected delivery window has started."])
    if not window.accepting_orders:
        raise QuoteChanged(["The selected delivery window is no longer taking orders."])
    store = db.scalar(
        select(Store).where(Store.id == household.store_id).with_for_update(read=True)
    )
    assert store is not None
    basket = price_basket(db, store, items, window, lock=True)
    current = basket.snapshot()
    if current != reviewed_quote:
        reasons, removed = quote_changes(reviewed_quote, current)
        raise QuoteChanged(reasons, removed)

    # The delivery window may have started while this transaction waited on reads.
    now = clock()
    if window.starts_at <= now:
        raise QuoteChanged(["The selected delivery window has started."])

    subtotal = basket.subtotal_paise
    if subtotal < basket.minimum_paise:
        raise OrderError("Your basket is below this store’s minimum order.", 422)

    order = Order(
        household_id=household.id,
        store_id=household.store_id,
        window_id=window.id,
        submission_id=submission_id,
        submission_digest=digest,
        resident_name=name,
        mobile=mobile,
        state=OrderState.REQUESTED,
        subtotal_paise=subtotal,
        fee_paise=basket.fee_paise,
        placed_at=now,
        lines=[
            OrderLine(
                product_id=product.id,
                name=product.name,
                unit=product.unit,
                unit_price_paise=product.price_paise,
                quantity=items[product.id],
            )
            for product in basket.products
        ],
    )
    db.add(order)
    db.flush()
    return order
