from datetime import datetime
from itertools import groupby
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadData, URLSafeSerializer
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from shopitnear import delivery
from shopitnear.access import (
    authenticate_staff,
    demo_staff_member,
    find_invitation,
    read_receipt_token,
    receipt_token,
)
from shopitnear.catalogue import available_products
from shopitnear.localization import translate
from shopitnear.models import DeliveryWindow, Invitation, Order, OrderState, Product, StaffMember
from shopitnear.orders import (
    ContactError,
    OrderError,
    QuoteChanged,
    effective_status,
    next_window,
    price_basket,
    quote_changes,
    submit_order,
    upcoming_windows,
    window_snapshot,
)

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
local_zone = ZoneInfo("Asia/Kolkata")


def rupees(paise: int) -> str:
    whole, remainder = divmod(paise, 100)
    return f"₹{whole:,}.{remainder:02d}" if remainder else f"₹{whole:,}"


def local_time(value: datetime) -> str:
    return value.astimezone(local_zone).strftime("%I:%M %p").lstrip("0")


def window_label(start: datetime, end: datetime, locale: str = "en") -> str:
    if locale == "hi":
        months = "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split()
        local_start = start.astimezone(local_zone)
        day = f"{local_start.day} {months[local_start.month - 1]}"
        return f"{day}, {local_start:%H:%M}–{end.astimezone(local_zone):%H:%M} IST"
    day = start.astimezone(local_zone).strftime("%d %b").lstrip("0")
    return f"{day}, {local_time(start)}–{local_time(end)} IST"


templates.env.filters["rupees"] = rupees
templates.env.globals["window_label"] = window_label


def db_session(request: Request):
    with request.app.state.sessions() as db:
        yield db


async def read_form(request: Request) -> FormData:
    return await request.form()


DB = Annotated[Session, Depends(db_session)]
Form = Annotated[FormData, Depends(read_form)]


def render(request: Request, page: str, status: int = 200, **context):
    csrf = request.session.setdefault("csrf", token_urlsafe(24))
    staff_page = request.url.path.startswith("/staff")
    selected = request.query_params.get("lang")
    if not staff_page and request.method == "GET" and selected in {"en", "hi"}:
        request.session["locale"] = selected
    locale = "en" if staff_page else request.session.get("locale", "en")
    switch_path = request.url.path
    if switch_path in ("/orders", "/checkout/window") or switch_path.endswith("/reorder"):
        switch_path = "/checkout"
    elif switch_path == "/cart":
        switch_path = "/shop"
    switch_lang = "en" if locale == "hi" else "hi"
    return templates.TemplateResponse(
        request,
        page,
        {
            "csrf": csrf,
            "locale": locale,
            "staff_page": staff_page,
            "switch_url": f"{switch_path}?{urlencode({'lang': switch_lang})}",
            "t": lambda message: translate(message, locale),
            **context,
        },
        status_code=status,
    )


def go(request: Request, route: str, **params) -> RedirectResponse:
    return RedirectResponse(request.url_for(route, **params), status_code=303)


def field(form: FormData, key: str) -> str:
    value = form.get(key, "")
    return value if isinstance(value, str) else ""


def verify_csrf(request: Request, form: FormData) -> None:
    expected = request.session.get("csrf")
    supplied = field(form, "csrf")
    if not expected or not supplied.isascii() or not compare_digest(expected, supplied):
        raise OrderError("Reload the page and try again.", 403)


def current_invite(request: Request, db: Session) -> Invitation | None:
    invitation_id = request.session.get("invite")
    grant = db.get(Invitation, invitation_id) if invitation_id else None
    return grant if grant and grant.active else None


def current_staff(request: Request, db: Session) -> StaffMember | None:
    if request.session.get("local_staff") and not local_counter_allowed(request):
        return None
    staff_id = request.session.get("staff")
    member = db.get(StaffMember, staff_id) if staff_id else None
    return member if member and member.active else None


def local_counter_allowed(request: Request) -> bool:
    return (
        request.app.state.settings.local_demo
        and request.client is not None
        and request.client.host in {"127.0.0.1", "::1"}
        and request.url.hostname in {"127.0.0.1", "localhost", "::1"}
        and not request.headers.get("forwarded")
        and not request.headers.get("x-forwarded-for")
        and not request.headers.get("x-forwarded-host")
    )


def cart_items(request: Request) -> dict[int, int]:
    return {int(key): value for key, value in request.session.get("cart", {}).items()}


def save_cart(request: Request, items: dict[int, int]) -> None:
    request.session["cart"] = {str(key): value for key, value in items.items()}


def quantity_fields(form: FormData) -> dict[int, int]:
    try:
        items = {
            int(key.removeprefix("quantity_")): int(value)
            for key, value in form.items()
            if key.startswith("quantity_") and isinstance(value, str) and value not in ("", "0")
        }
    except ValueError as error:
        raise OrderError("Review the basket and try again.", 422) from error
    if not items or any(not 1 <= quantity <= 20 for quantity in items.values()):
        raise OrderError("Choose at least one item. You can request up to 20 of each.", 422)
    return items


def quote_serializer(request: Request) -> URLSafeSerializer:
    return URLSafeSerializer(
        request.app.state.settings.session_secret, salt="shopitnear-checkout-v1"
    )


def render_checkout(
    request: Request,
    db: Session,
    grant: Invitation,
    *,
    status: int = 200,
    reasons: list[str] | None = None,
    removed: list[str] | None = None,
    contact: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    previous: dict | None = None,
):
    household = grant.household
    store = household.store
    items = cart_items(request)
    windows = upcoming_windows(db, store.id, request.app.state.clock())
    selected = request.session.get("checkout_window")
    window = (
        next((candidate for candidate in windows if candidate.id == selected), None)
        if selected is not None
        else next(iter(windows), None)
    )
    basket = price_basket(db, store, items, window)
    reasons = list(reasons or [])
    removed = list(removed or [])
    if previous and window:
        new_reasons, new_removed = quote_changes(previous, basket.snapshot())
        reasons = list(dict.fromkeys(reasons + new_reasons))
        removed = list(dict.fromkeys(removed + new_removed))
    if basket.items != items:
        save_cart(request, basket.items)
        message = "Some items are no longer available and were removed."
        if message not in reasons:
            reasons.append(message)
        missing_names = {line[0]: line[3] for line in previous["lines"]} if previous else {}
        removed = list(
            dict.fromkeys(
                removed
                + [
                    name
                    for product_id, name in missing_names.items()
                    if product_id not in basket.items
                ]
            )
        )
    can_submit = windows and basket.items and basket.subtotal_paise >= basket.minimum_paise
    quote = None
    if can_submit:
        quote = quote_serializer(request).dumps(
            {
                "household": household.id,
                "submission": str(uuid4()),
                "basket": basket.snapshot(),
                "windows": {str(option.id): window_snapshot(option) for option in windows},
            }
        )
    return render(
        request,
        "checkout.html",
        status,
        household=household,
        basket=basket,
        windows=windows,
        quote=quote,
        reasons=reasons,
        removed=removed,
        contact=contact or {},
        errors=errors or {},
        previous_total=(
            previous["fee"] + sum(line[1] * line[2] for line in previous["lines"])
            if previous and reasons
            else None
        ),
        previous_window=(
            tuple(datetime.fromisoformat(value) for value in previous["window"][1:])
            if previous and (not window or previous["window"][1:] != window_snapshot(window)[1:])
            else None
        ),
    )


def receipt_order(request: Request, db: Session, token: str) -> Order:
    order_id = read_receipt_token(request.app.state.settings.session_secret, token)
    order = db.get(Order, order_id) if order_id else None
    if order is None:
        raise OrderError("This receipt is unavailable.", 404)
    return order


async def error_response(request: Request, error: OrderError):
    return render(
        request,
        "error.html",
        error.status,
        message=str(error),
        back_url="/staff/queue" if request.url.path.startswith("/staff") else "/shop",
    )


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def ready(db: DB) -> JSONResponse:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse({"status": "database unavailable"}, status_code=503)
    return JSONResponse({"status": "ready"})


@router.get("/")
def home(request: Request):
    return render(request, "home.html")


@router.get("/invite/{token}")
def invite(request: Request, token: str, db: DB):
    if find_invitation(db, token) is None:
        raise OrderError("This invitation is unavailable. Ask the store for a new link.", 404)
    return render(request, "invite.html")


@router.post("/invite/{token}")
def redeem(request: Request, token: str, form: Form, db: DB):
    verify_csrf(request, form)
    grant = find_invitation(db, token)
    if grant is None:
        raise OrderError("This invitation is unavailable. Ask the store for a new link.", 404)
    if request.session.get("invite") != grant.id:
        request.session.pop("cart", None)
        request.session.pop("checkout_window", None)
    request.session["invite"] = grant.id
    return go(request, "shop")


@router.get("/shop")
def shop(request: Request, db: DB):
    try:
        grant = current_invite(request, db)
        if grant is None:
            return go(request, "home")
        household = grant.household
        return render(
            request,
            "shop.html",
            household=household,
            store=household.store,
            products=available_products(db, household.store_id),
            window=next_window(db, household.store_id, request.app.state.clock()),
            quantities=cart_items(request),
        )
    except SQLAlchemyError:
        db.rollback()
        return render(request, "shop.html", 503, catalogue_unavailable=True)


@router.post("/cart")
def update_cart(request: Request, form: Form, db: DB):
    verify_csrf(request, form)
    grant = current_invite(request, db)
    if not grant:
        raise OrderError("Open your household invitation before placing an order.", 403)
    save_cart(request, quantity_fields(form))
    return go(request, "checkout")


@router.get("/checkout")
def checkout(request: Request, db: DB, window_id: int | None = None):
    grant = current_invite(request, db)
    if not grant:
        return go(request, "home")
    if window_id is not None:
        request.session["checkout_window"] = window_id
    return render_checkout(request, db, grant)


def selected_window(form: FormData) -> int:
    try:
        return int(field(form, "window_id"))
    except ValueError as error:
        raise OrderError("Choose a delivery date and time.", 422) from error


def checkout_contact(form: FormData) -> dict[str, str]:
    return {name: field(form, name) for name in ("resident_name", "mobile")}


@router.post("/checkout/window")
def choose_window(request: Request, form: Form, db: DB):
    verify_csrf(request, form)
    grant = current_invite(request, db)
    if not grant:
        return go(request, "home")
    window_id = selected_window(form)
    windows = upcoming_windows(db, grant.household.store_id, request.app.state.clock())
    contact = checkout_contact(form)
    if window_id not in {window.id for window in windows}:
        request.session["checkout_window"] = 0
        return render_checkout(
            request,
            db,
            grant,
            status=409,
            contact=contact,
            reasons=[
                "The selected delivery window is no longer taking orders.",
                "Choose a delivery date and time.",
            ],
        )
    request.session["checkout_window"] = window_id
    return render_checkout(request, db, grant, contact=contact)


@router.post("/orders")
def place_order(request: Request, form: Form, db: DB):
    verify_csrf(request, form)
    grant = current_invite(request, db)
    if not grant:
        raise OrderError("Open your household invitation before placing an order.", 403)
    try:
        review = quote_serializer(request).loads(field(form, "quote"))
    except BadData as error:
        raise OrderError("Review the basket and try again.", 422) from error
    if review["household"] != grant.household_id:
        raise OrderError("Review the basket and try again.", 403)
    previous = review["basket"]
    items = {line[0]: line[1] for line in previous["lines"]}
    contact = checkout_contact(form)
    default = previous["window"]
    if field(form, "window_id"):
        window_id = selected_window(form)
    elif default:
        window_id = default[0]
    else:
        raise OrderError("Choose a delivery date and time.", 422)
    windows = review.get("windows", {str(default[0]): default} if default else {})
    chosen = windows.get(str(window_id))
    if chosen is None:
        request.session["checkout_window"] = 0
        save_cart(request, items)
        return render_checkout(
            request,
            db,
            grant,
            status=409,
            contact=contact,
            reasons=["Choose a delivery date and time."],
        )
    previous = {**previous, "window": chosen}
    try:
        order = submit_order(
            db,
            household=grant.household,
            submission_id=UUID(review["submission"]),
            window_id=window_id,
            resident_name=contact["resident_name"],
            mobile=contact["mobile"],
            items=items,
            reviewed_quote=previous,
            clock=request.app.state.clock,
        )
    except ContactError as error:
        request.session["checkout_window"] = window_id
        save_cart(request, items)
        return render_checkout(
            request,
            db,
            grant,
            status=422,
            contact=contact,
            errors=error.fields,
            previous=previous,
        )
    except QuoteChanged as error:
        db.rollback()
        save_cart(request, items)
        available = upcoming_windows(db, grant.household.store_id, request.app.state.clock())
        available_ids = {window.id for window in available}
        request.session["checkout_window"] = window_id if window_id in available_ids else 0
        reasons = error.reasons
        if window_id not in available_ids:
            reasons = [*reasons, "Choose a delivery date and time."]
        return render_checkout(
            request,
            db,
            grant,
            status=409,
            reasons=reasons,
            removed=error.removed,
            contact=contact,
            previous=previous,
        )
    db.commit()
    if cart_items(request) == items:
        request.session.pop("cart", None)
        request.session.pop("checkout_window", None)
    token = receipt_token(request.app.state.settings.session_secret, order.id)
    return go(request, "receipt", token=token)


@router.get("/receipt/{token}")
def receipt(request: Request, token: str, db: DB):
    order = receipt_order(request, db, token)
    return render(
        request,
        "receipt.html",
        order=order,
        token=token,
        state=effective_status(order, request.app.state.clock()),
        missed=delivery.order_has_missed_drop(db, order.id),
    )


@router.post("/receipt/{token}/reorder")
def reorder(request: Request, token: str, form: Form, db: DB):
    verify_csrf(request, form)
    order = receipt_order(request, db, token)
    grant = current_invite(request, db)
    if not grant or grant.household_id != order.household_id:
        raise OrderError("Open this household’s invitation before reordering.", 403)
    request.session.pop("cart", None)
    request.session.pop("checkout_window", None)
    return go(request, "shop")


@router.get("/staff/sign-in")
def sign_in(request: Request):
    return render(request, "sign_in.html", local_demo=local_counter_allowed(request))


@router.post("/staff/sign-in")
def staff_login(request: Request, form: Form, db: DB):
    verify_csrf(request, form)
    if field(form, "open_demo") == "yes":
        if not local_counter_allowed(request):
            raise OrderError("The demo counter is available only on the local machine.", 403)
        staff = demo_staff_member(db)
        if staff is None:
            raise OrderError("Set up the demo store before opening the counter.", 503)
        request.session["staff"] = staff.id
        request.session["local_staff"] = True
        request.session.pop("csrf", None)
        return go(request, "staff_queue")

    username = field(form, "username").strip().lower()
    password = field(form, "password")
    staff = (
        authenticate_staff(db, username, password)
        if (1 <= len(username) <= 80 and 1 <= len(password) <= 128)
        else None
    )
    if staff is None:
        return render(
            request,
            "sign_in.html",
            401,
            message="Check your username and password.",
            local_demo=local_counter_allowed(request),
        )
    request.session["staff"] = staff.id
    request.session.pop("local_staff", None)
    request.session.pop("csrf", None)
    return go(request, "staff_queue")


@router.post("/staff/sign-out")
def staff_logout(request: Request, form: Form):
    verify_csrf(request, form)
    request.session.pop("staff", None)
    request.session.pop("local_staff", None)
    request.session.pop("csrf", None)
    return go(request, "sign_in")


@router.get("/staff/queue")
def staff_queue(request: Request, db: DB):
    staff = current_staff(request, db)
    if not staff:
        return go(request, "sign_in")
    now = request.app.state.clock()
    requests, runs = delivery.queue(db, staff.store_id, now)
    run_details = [
        (
            run,
            [
                (tower, list(attempts))
                for tower, attempts in groupby(
                    delivery.run_attempts(db, run.id),
                    key=lambda attempt: attempt.order.household.tower,
                )
            ],
        )
        for run in runs
    ]
    return render(
        request,
        "queue.html",
        store=staff.store,
        requests=requests,
        runs=run_details,
        now=now,
        missed=delivery.missed_orders(db, staff.store_id),
        windows=upcoming_windows(db, staff.store_id, now),
    )


@router.get("/staff/orders/manual")
def staff_manual_form(request: Request, db: DB):
    staff = current_staff(request, db)
    if staff is None:
        return go(request, "sign_in")
    return render(
        request,
        "manual_order.html",
        store=staff.store,
        windows=upcoming_windows(db, staff.store_id, request.app.state.clock()),
        submission_id=uuid4(),
        values={},
    )


@router.post("/staff/orders/manual")
def staff_manual_submit(request: Request, form: Form, db: DB):
    staff = current_staff(request, db)
    if staff is None:
        raise OrderError("Sign in to log orders.", 403)
    verify_csrf(request, form)
    try:
        submission_id = UUID(field(form, "submission_id"))
    except ValueError:
        raise OrderError("Open the manual order form again.", 422) from None
    values = {
        name: field(form, name)
        for name in (
            "source",
            "tower",
            "flat",
            "shopping_list",
            "resident_name",
            "mobile",
            "window_id",
        )
    }
    try:
        window_id = selected_window(form)
        delivery.log_manual_order(
            db,
            staff.store_id,
            source=values["source"],
            tower=values["tower"],
            flat=values["flat"],
            shopping_list=values["shopping_list"],
            resident_name=values["resident_name"],
            mobile=values["mobile"],
            submission_id=submission_id,
            window_id=window_id,
            clock=request.app.state.clock,
        )
    except OrderError as error:
        db.rollback()
        return render(
            request,
            "manual_order.html",
            error.status,
            store=staff.store,
            windows=upcoming_windows(db, staff.store_id, request.app.state.clock()),
            submission_id=submission_id,
            values=values,
            message=next(iter(error.fields.values()))
            if isinstance(error, ContactError)
            else str(error),
        )
    db.commit()
    return go(request, "staff_queue")


def adjustment_serializer(request: Request) -> URLSafeSerializer:
    return URLSafeSerializer(
        request.app.state.settings.session_secret, salt="shopitnear-adjustment-v1"
    )


@router.get("/staff/orders/{order_id}/edit")
def staff_edit(request: Request, order_id: UUID, db: DB):
    staff = current_staff(request, db)
    if staff is None:
        return go(request, "sign_in")
    order = delivery.staff_order(db, staff.store_id, order_id)
    now = request.app.state.clock()
    if effective_status(order, now) != OrderState.REQUESTED:
        raise OrderError("The request can no longer be confirmed.")
    windows = upcoming_windows(db, staff.store_id, now)
    if all(window.id != order.window_id for window in windows):
        windows = [order.window, *windows]
    products = list(
        db.scalars(select(Product).where(Product.store_id == staff.store_id).order_by(Product.name))
    )
    return render(
        request,
        "staff_edit.html",
        order=order,
        windows=windows,
        products=products,
        quantities={line.product_id: line.quantity for line in order.lines},
    )


@router.post("/staff/orders/{order_id}/edit")
def staff_review(request: Request, order_id: UUID, form: Form, db: DB):
    staff = current_staff(request, db)
    if staff is None:
        raise OrderError("Sign in to edit orders.", 403)
    verify_csrf(request, form)
    order = delivery.staff_order(db, staff.store_id, order_id)
    window = db.get(DeliveryWindow, selected_window(form))
    if not window:
        raise OrderError("That delivery window is unavailable. Choose another window.")
    original = delivery.order_snapshot(order)
    revised = delivery.revision_snapshot(
        db, order, window, quantity_fields(form), now=request.app.state.clock()
    )
    review = adjustment_serializer(request).dumps(
        {"order": str(order.id), "staff": staff.id, "original": original, "revised": revised}
    )
    return render(
        request,
        "staff_review.html",
        order=order,
        window=window,
        revised=revised,
        total=sum(line[1] * line[2] for line in revised["lines"]) + revised["fee"],
        review=review,
    )


@router.post("/staff/orders/{order_id}/confirm")
def staff_confirm(request: Request, order_id: UUID, form: Form, db: DB):
    staff = current_staff(request, db)
    if not staff:
        raise OrderError("Sign in to confirm orders.", 403)
    verify_csrf(request, form)
    review = None
    if field(form, "adjustment"):
        try:
            review = adjustment_serializer(request).loads(field(form, "adjustment"))
        except BadData as error:
            raise OrderError("Open the request and review the changes again.", 422) from error
        if review["staff"] != staff.id or review["order"] != str(order_id):
            raise OrderError("That adjustment does not belong to this order.", 403)
        if field(form, "agreed") != "yes":
            raise OrderError("Record the resident’s agreement before confirming changes.", 422)
    delivery.confirm_order(
        db, staff.store_id, order_id, request.app.state.clock, staff_id=staff.id, review=review
    )
    db.commit()
    return go(request, "staff_queue")


@router.post("/staff/runs/{run_id}/close")
def staff_close_run(request: Request, run_id: int, form: Form, db: DB):
    staff = current_staff(request, db)
    if not staff:
        raise OrderError("Sign in to close delivery runs.", 403)
    verify_csrf(request, form)
    try:
        missed = {UUID(str(value)) for value in form.getlist("missed_order")}
    except ValueError:
        raise OrderError("Review the missed deliveries and try again.", 422) from None
    delivery.close_run(db, staff.store_id, run_id, request.app.state.clock, missed_order_ids=missed)
    db.commit()
    return go(request, "staff_queue")


@router.post("/staff/missed/{attempt_id}/resolve")
def staff_resolve_missed(request: Request, attempt_id: int, form: Form, db: DB):
    staff = current_staff(request, db)
    if not staff:
        raise OrderError("Sign in to resolve missed deliveries.", 403)
    verify_csrf(request, form)
    resolution = field(form, "resolution")
    if resolution == "reschedule":
        target_id = selected_window(form)
    elif resolution == "cancel":
        target_id = None
    else:
        raise OrderError("Choose a new window or cancel the missed order.", 422)
    delivery.resolve_missed(
        db, staff.store_id, attempt_id, target_id=target_id, clock=request.app.state.clock
    )
    db.commit()
    return go(request, "staff_queue")
