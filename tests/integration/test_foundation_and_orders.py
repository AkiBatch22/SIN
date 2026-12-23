import re
import runpy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from conftest import COUNTER_PASSWORD, INVITE
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError

from shopitnear.models import (
    DeliveryAttempt,
    DeliveryRun,
    DeliveryWindow,
    Household,
    Invitation,
    Order,
    OrderAdjustment,
    Product,
    StaffMember,
    Store,
)
from shopitnear.setup import seed_demo


class Inputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        name = values.get("name")
        if tag == "input" and name:
            self.values[name] = values.get("value", "")


def resident_cart(client, count=1):
    invite = client.get(f"/invite/{INVITE}")
    assert invite.status_code == 200
    opened = client.post(
        f"/invite/{INVITE}",
        data={"csrf": Inputs(invite.text).values["csrf"]},
        follow_redirects=False,
    )
    assert opened.status_code == 303
    shop = client.get("/shop")
    fields = Inputs(shop.text).values
    products = [name for name in fields if name.startswith("quantity_")][:count]
    checkout = client.post("/cart", data={"csrf": fields["csrf"], **dict.fromkeys(products, "1")})
    assert checkout.status_code == 200
    return checkout_form(checkout.text)


def checkout_form(html):
    fields = Inputs(html).values
    return {
        "csrf": fields["csrf"],
        "quote": fields["quote"],
        "resident_name": "Demo Resident",
        "mobile": "9999999999",
    }


def login(staff):
    page = staff.get("/staff/sign-in")
    result = staff.post(
        "/staff/sign-in",
        data={
            "csrf": Inputs(page.text).values["csrf"],
            "username": "counter",
            "password": COUNTER_PASSWORD,
        },
        follow_redirects=False,
    )
    assert result.status_code == 303


def test_migrations_seed_and_readiness(app, client, clock):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ready"}
    with app.state.sessions.begin() as db:
        assert db.connection().dialect.name == "postgresql"
        assert (
            db.connection().exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
            == "0003"
        )
        seed_demo(db, token=INVITE, password=COUNTER_PASSWORD, now=clock(), window_minutes=15)
        for model, expected in (
            (Store, 1),
            (Household, 1),
            (Invitation, 1),
            (StaffMember, 1),
            (Product, 3),
            (DeliveryWindow, 1),
        ):
            assert db.scalar(select(func.count()).select_from(model)) == expected


def test_readiness_returns_service_unavailable_when_database_fails(app, client, monkeypatch):
    from shopitnear.web import db_session

    class Unavailable:
        def execute(self, statement):
            raise OperationalError("SELECT 1", None, OSError("database offline"))

    monkeypatch.setitem(app.dependency_overrides, db_session, lambda: Unavailable())
    result = client.get("/health/ready")
    assert result.status_code == 503
    assert result.json() == {"status": "database unavailable"}
    assert client.get("/health/live").status_code == 200


def test_concurrent_submit_resolves_to_one_order(app, client):
    payload = resident_cart(client)
    cookies = dict(client.cookies)

    def submit():
        with TestClient(app, cookies=cookies) as duplicate:
            return duplicate.post("/orders", data=payload, follow_redirects=False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: submit(), range(2)))
    assert [response.status_code for response in responses] == [303, 303]
    assert len({response.headers["location"] for response in responses}) == 1
    changed = client.post("/orders", data={**payload, "resident_name": "Different order"})
    assert changed.status_code == 409
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 1


def test_guest_cannot_use_counter_and_receipt_is_scoped(app, client):
    payload = resident_cart(client)
    first = client.post("/orders", data=payload, follow_redirects=False)
    second = client.post("/orders", data=resident_cart(client), follow_redirects=False)
    assert first.status_code == second.status_code == 303
    first_link = urlsplit(first.headers["location"]).path
    second_link = urlsplit(second.headers["location"]).path
    with app.state.sessions() as db:
        order_id = db.scalar(
            select(Order.id).where(Order.resident_name == "Demo Resident").limit(1)
        )

    with TestClient(app) as stranger:
        assert stranger.get("/shop", follow_redirects=False).status_code == 303
        receipt = stranger.get(first_link)
        assert receipt.status_code == 200
        assert "9999999999" not in receipt.text
        assert second_link not in receipt.text
        assert stranger.get("/receipt/invalid").status_code == 404
        assert stranger.get("/staff/queue", follow_redirects=False).status_code == 303
        assert stranger.post(f"/staff/orders/{order_id}/confirm", data={}).status_code == 403


@pytest.mark.parametrize("change", ["csrf", "bad_mobile", "empty_basket"])
def test_bad_requests_create_no_orders(app, client, change):
    payload = resident_cart(client)
    if change == "csrf":
        payload["csrf"] = "wrong"
    elif change == "bad_mobile":
        payload["mobile"] = "1"
    response = (
        client.post("/cart", data={"csrf": payload["csrf"]})
        if change == "empty_basket"
        else client.post("/orders", data=payload)
    )
    assert response.status_code == (403 if change == "csrf" else 422)
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 0


def test_confirm_and_close_are_repeatable_and_respect_window(app, client, clock):
    order_response = client.post("/orders", data=resident_cart(client), follow_redirects=False)
    receipt = urlsplit(order_response.headers["location"]).path
    with TestClient(app) as staff:
        login(staff)
        queue = staff.get("/staff/queue")
        confirm = re.search(r'action="(/staff/orders/[^"]+/confirm)"', queue.text)[1]
        csrf = Inputs(queue.text).values["csrf"]
        for _ in range(2):
            assert (
                staff.post(confirm, data={"csrf": csrf}, follow_redirects=False).status_code == 303
            )
        assert "Confirmed" in client.get(receipt).text
        with app.state.sessions() as db:
            run_id = db.scalar(select(DeliveryRun.id))
            assert db.scalar(select(func.count()).select_from(DeliveryAttempt)) == 1
        close = f"/staff/runs/{run_id}/close"
        assert staff.post(close, data={"csrf": csrf}).status_code == 409
        clock.advance(minutes=15)
        for _ in range(2):
            assert staff.post(close, data={"csrf": csrf}, follow_redirects=False).status_code == 303
        assert "Delivered" in client.get(receipt).text
        with app.state.sessions() as db:
            attempt = db.scalar(select(DeliveryAttempt))
            assert attempt.delivered_at == clock()
            assert attempt.order.delivered_at == attempt.delivered_at


def test_request_cannot_be_confirmed_at_cutoff(app, client, clock):
    response = client.post("/orders", data=resident_cart(client), follow_redirects=False)
    with app.state.sessions() as db:
        order_id = db.scalar(select(Order.id))
    clock.advance(minutes=15)
    with TestClient(app) as staff:
        login(staff)
        csrf = Inputs(staff.get("/staff/queue").text).values["csrf"]
        blocked = staff.post(f"/staff/orders/{order_id}/confirm", data={"csrf": csrf})
        assert blocked.status_code == 409
    assert "Cancelled" in client.get(response.headers["location"]).text


def test_demo_counter_is_password_free_only_on_loopback(app):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as local:
        assert "Open demo counter" not in local.get("/staff/sign-in").text
        app.state.settings.local_demo = True
        page = local.get("/staff/sign-in")
        assert "Open demo counter" in page.text
        assert 'type="password"' not in page.text
        payload = {"csrf": Inputs(page.text).values["csrf"], "open_demo": "yes"}
        assert local.post("/staff/sign-in", data={**payload, "csrf": "bad"}).status_code == 403
        assert local.post("/staff/sign-in", data=payload, follow_redirects=False).status_code == 303
        assert local.get("/staff/queue").status_code == 200
        assert (
            local.get(
                "/staff/queue", headers={"Forwarded": "for=192.0.2.4"}, follow_redirects=False
            ).status_code
            == 303
        )
        assert (
            "Open demo counter"
            not in local.get("/staff/sign-in", headers={"Host": "preview.example.test"}).text
        )
    with TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.4", 50000)) as remote:
        page = remote.get("/staff/sign-in")
        assert "Open demo counter" not in page.text
        payload = {"csrf": Inputs(page.text).values["csrf"], "open_demo": "yes"}
        assert remote.post("/staff/sign-in", data=payload).status_code == 403


def test_hosted_entrypoint_uses_https_and_disables_the_local_counter(database, monkeypatch):
    monkeypatch.delenv("SHOPITNEAR_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL", database[0].replace("postgresql+psycopg://", "postgresql://")
    )
    monkeypatch.setenv("SHOPITNEAR_SESSION_SECRET", "shopitnear-test-session-for-hosted-app")
    monkeypatch.setenv("SHOPITNEAR_LOCAL_DEMO", "true")
    monkeypatch.setenv("VERCEL_URL", "demo.vercel.app")
    entrypoint = Path(__file__).resolve().parents[2] / "app.py"
    hosted = runpy.run_path(str(entrypoint))["app"]
    with TestClient(hosted, base_url="https://demo.vercel.app") as browser:
        assert browser.get("/health/ready").json() == {"status": "ready"}
        login = browser.get("/staff/sign-in")
        assert 'type="password"' in login.text
        assert "Open demo counter" not in login.text
        assert "secure" in login.headers["set-cookie"].lower()
        assert browser.get("/static/shop.css").status_code == 200
        assert browser.get("/", headers={"Host": "unknown.example.test"}).status_code == 400


def test_manual_orders_share_run_and_missed_drops_can_be_resolved(app, client, clock):
    response = client.post("/orders", data=resident_cart(client), follow_redirects=False)
    receipt = response.headers["location"]
    with app.state.sessions.begin() as db:
        order = db.scalar(select(Order))
        web_id, first_window = order.id, order.window_id
        later = DeliveryWindow(
            store_id=order.store_id,
            starts_at=clock() + timedelta(days=1),
            ends_at=clock() + timedelta(days=1, hours=1),
        )
        db.add(later)
        db.flush()
        later_id = later.id

    with TestClient(app) as staff:
        login(staff)
        csrf = Inputs(staff.get("/staff/queue").text).values["csrf"]
        assert staff.post(f"/staff/orders/{web_id}/confirm", data={"csrf": csrf}).is_success
        for source, flat in (("Intercom", "101"), ("WhatsApp", "202")):
            manual = "/staff/orders/manual"
            page = staff.get(manual)
            payload = {
                **Inputs(page.text).values,
                "source": source,
                "tower": "Tower A",
                "flat": flat,
                "window_id": first_window,
                "shopping_list": f"2 bread from {source}",
            }
            for _ in range(2):
                result = staff.post(manual, data=payload, follow_redirects=False)
                assert result.status_code == 303, result.text
        queue = staff.get("/staff/queue")
        assert "2 bread from Intercom" in queue.text and "2 bread from WhatsApp" in queue.text
        with app.state.sessions() as db:
            orders = {order.source: order for order in db.scalars(select(Order))}
            assert db.scalar(select(func.count()).select_from(Order)) == 3
            assert orders["Intercom"].household_id == orders["Web"].household_id
            assert db.scalar(select(func.count()).select_from(Invitation)) == 1
            run_id = db.scalars(select(DeliveryRun.id)).one()
            intercom_id, whatsapp_id = orders["Intercom"].id, orders["WhatsApp"].id

        clock.advance(minutes=15)
        close = f"/staff/runs/{run_id}/close"
        missed = {"csrf": csrf, "missed_order": [str(web_id), str(whatsapp_id)]}
        for _ in range(2):
            assert staff.post(close, data=missed, follow_redirects=False).status_code == 303
        assert staff.post(close, data={"csrf": csrf}).status_code == 409
        assert 'data-state="Missed"' in client.get(receipt).text
        assert "Missed deliveries" in staff.get("/staff/queue").text
        with app.state.sessions() as db:
            attempts = {a.order_id: a for a in db.scalars(select(DeliveryAttempt))}
            assert attempts[intercom_id].delivered_at == clock()
            assert attempts[web_id].missed_at == attempts[whatsapp_id].missed_at == clock()
            assert attempts[web_id].delivered_at is None
            web_attempt, whatsapp_attempt = attempts[web_id].id, attempts[whatsapp_id].id

        for attempt_id, payload in (
            (web_attempt, {"resolution": "reschedule", "window_id": later_id}),
            (whatsapp_attempt, {"resolution": "cancel"}),
        ):
            follow_up = staff.post(
                f"/staff/missed/{attempt_id}/resolve",
                data={"csrf": csrf, **payload},
                follow_redirects=False,
            )
            assert follow_up.status_code == 303
        queue = staff.get("/staff/queue")
        assert "Missed deliveries" not in queue.text
        assert 'data-state="Missed"' in queue.text
        updated = client.get(receipt).text
        assert 'data-state="Confirmed"' in updated and "24 Dec" in updated
        with app.state.sessions() as db:
            assert db.get(Order, whatsapp_id).state == "Cancelled"
            assert db.get(Order, web_id).window_id == later_id
            assert db.get(DeliveryAttempt, web_attempt).missed_at == clock()
            assert db.scalar(select(func.count()).select_from(DeliveryAttempt)) == 4


def test_checkout_reprices_and_removes_unavailable_items_before_saving(app, client):
    payload = resident_cart(client, count=2)
    with app.state.sessions.begin() as db:
        db.execute(update(Product).where(Product.sku == "eggs").values(price_paise=6400))
        db.execute(update(Product).where(Product.sku == "milk").values(available=False))
        db.execute(update(Store).values(fee_paise=500))

    review = client.post("/orders", data=payload, follow_redirects=False)
    assert review.status_code == 409
    assert "price or details changed" in review.text
    assert "delivery fee or minimum order changed" in review.text
    assert "Removed items · Toned milk" in review.text
    assert "Previously reviewed total · ₹82" in review.text
    assert "₹69" in review.text
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 0

    accepted = client.post("/orders", data=checkout_form(review.text), follow_redirects=False)
    assert accepted.status_code == 303
    with app.state.sessions() as db:
        order = db.scalar(select(Order))
        assert order.subtotal_paise == 6400
        assert order.fee_paise == 500
        assert [line.name for line in order.lines] == ["Farm eggs"]


def test_window_starts_between_review_and_submission(app, client, clock):
    payload = resident_cart(client)
    clock.advance(minutes=15)
    with app.state.sessions.begin() as db:
        seed_demo(db, token=INVITE, password=COUNTER_PASSWORD, now=clock(), window_minutes=15)
    review = client.post("/orders", data=payload, follow_redirects=False)
    assert review.status_code == 409
    assert "The selected delivery window has started." in review.text
    assert "Previous delivery window" in review.text
    assert '<option value="" selected disabled>' in review.text
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 0
        next_id = db.scalar(select(DeliveryWindow.id).where(DeliveryWindow.starts_at > clock()))
    accepted = client.post(
        "/orders", data={**checkout_form(review.text), "window_id": next_id}, follow_redirects=False
    )
    assert accepted.status_code == 303
    with app.state.sessions() as db:
        assert db.scalar(select(Order)).window.starts_at > clock()


def test_receipt_reorder_clears_the_basket_for_its_household(app, client):
    submitted = client.post("/orders", data=resident_cart(client, count=2), follow_redirects=False)
    receipt_path = urlsplit(submitted.headers["location"]).path
    with app.state.sessions.begin() as db:
        db.execute(update(Product).where(Product.sku == "eggs").values(price_paise=6300))
        db.execute(update(Product).where(Product.sku == "milk").values(available=False))

    resident_cart(client)
    receipt_page = client.get(receipt_path)
    reopened = client.post(
        f"{receipt_path}/reorder", data={"csrf": Inputs(receipt_page.text).values["csrf"]}
    )
    assert reopened.status_code == 200
    assert reopened.url.path == "/shop"
    quantities = [
        value
        for name, value in Inputs(reopened.text).values.items()
        if name.startswith("quantity_")
    ]
    assert quantities == ["0", "0"]
    assert "₹63" in reopened.text
    assert "9999999999" not in reopened.text
    with app.state.sessions() as db:
        original = db.scalar(select(Order))
        assert original.subtotal_paise == 8200
        assert len(original.lines) == 2

    with TestClient(app) as uninvited:
        public_receipt = uninvited.get(receipt_path)
        assert public_receipt.status_code == 200
        assert (
            uninvited.post(
                f"{receipt_path}/reorder", data={"csrf": Inputs(public_receipt.text).values["csrf"]}
            ).status_code
            == 403
        )


def test_empty_and_unavailable_catalogue_have_distinct_messages(app, client, monkeypatch):
    from shopitnear.web import db_session

    resident_cart(client)
    with app.state.sessions.begin() as db:
        db.execute(update(Product).values(available=False))
    empty = client.get("/shop")
    assert empty.status_code == 200
    assert "The store has no items available yet." in empty.text

    class Unavailable:
        def get(self, *args):
            raise OperationalError("read", None, OSError("database offline"))

        def rollback(self):
            pass

    monkeypatch.setitem(app.dependency_overrides, db_session, lambda: Unavailable())
    unavailable = client.get("/shop")
    assert unavailable.status_code == 503
    assert "The catalogue is temporarily unavailable." in unavailable.text


def test_resident_can_select_a_different_date_and_reselect_if_it_closes(app, client, clock):
    with app.state.sessions.begin() as db:
        store_id = db.scalar(select(Store.id))
        alternate = DeliveryWindow(
            store_id=store_id,
            starts_at=clock() + timedelta(days=1),
            ends_at=clock() + timedelta(days=1, hours=1),
        )
        db.add(alternate)
        db.flush()
        alternate_id = alternate.id
    payload = resident_cart(client)
    rejected = client.post(
        "/orders", data={**payload, "window_id": alternate_id + 999}, follow_redirects=False
    )
    assert rejected.status_code == 409
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 0

    first = client.post(
        "/orders", data={**payload, "window_id": alternate_id}, follow_redirects=False
    )
    assert first.status_code == 303
    with app.state.sessions() as db:
        assert db.scalar(select(Order)).window_id == alternate_id

    payload = resident_cart(client)
    with app.state.sessions.begin() as db:
        db.get(DeliveryWindow, alternate_id).accepting_orders = False
    closed = client.post(
        "/orders", data={**payload, "window_id": alternate_id}, follow_redirects=False
    )
    assert closed.status_code == 409
    assert "no longer taking orders" in closed.text
    assert '<option value="" selected disabled>' in closed.text
    assert "Farm eggs" in closed.text
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 1


def test_staff_can_review_agree_and_confirm_an_adjustment_once(app, client, clock):
    submitted = client.post("/orders", data=resident_cart(client), follow_redirects=False)
    receipt_path = urlsplit(submitted.headers["location"]).path
    with app.state.sessions.begin() as db:
        order = db.scalar(select(Order))
        order_id, original_id = order.id, order.window_id
        milk_id = db.scalar(select(Product.id).where(Product.sku == "milk"))
        alternate = DeliveryWindow(
            store_id=order.store_id,
            starts_at=clock() + timedelta(days=1),
            ends_at=clock() + timedelta(days=1, hours=1),
        )
        db.add(alternate)
        db.flush()
        alternate_id = alternate.id

    with TestClient(app) as staff:
        login(staff)
        edit = staff.get(f"/staff/orders/{order_id}/edit")
        assert edit.status_code == 200
        review = staff.post(
            f"/staff/orders/{order_id}/edit",
            data={
                "csrf": Inputs(edit.text).values["csrf"],
                "window_id": alternate_id,
                f"quantity_{milk_id}": "2",
            },
        )
        assert review.status_code == 200
        assert "₹56" in review.text
        fields = Inputs(review.text).values
        payload = {"csrf": fields["csrf"], "adjustment": fields["adjustment"]}
        assert staff.post(f"/staff/orders/{order_id}/confirm", data=payload).status_code == 422
        assert "Requested" in client.get(receipt_path).text
        cookie_jar = dict(staff.cookies)

        def confirm():
            with TestClient(app, cookies=cookie_jar) as retry:
                return retry.post(
                    f"/staff/orders/{order_id}/confirm",
                    data={**payload, "agreed": "yes"},
                    follow_redirects=False,
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(lambda _: confirm(), range(2))) == [303, 303]

    receipt = client.get(receipt_path)
    assert "Updated by the store" in receipt.text
    assert "Confirmed" in receipt.text and "₹56" in receipt.text
    assert "24 Dec" in receipt.text
    assert "Toned milk" in receipt.text and "Farm eggs" not in receipt.text
    with app.state.sessions() as db:
        order = db.get(Order, order_id)
        assert order.window_id == alternate_id
        adjustment = db.scalar(select(OrderAdjustment))
        assert adjustment.original["window"][0] == original_id
        assert adjustment.original["lines"][0][3] == "Farm eggs"
        assert adjustment.revised["window"][0] == alternate_id
        attempt = db.scalar(select(DeliveryAttempt))
        assert attempt.order_id == order.id
        assert db.get(DeliveryRun, attempt.run_id).window_id == alternate_id
        assert db.scalar(select(func.count()).select_from(DeliveryAttempt)) == 1
