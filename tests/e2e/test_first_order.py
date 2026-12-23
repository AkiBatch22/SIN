import os
import re
import socket
import sys
from datetime import timedelta
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn
from conftest import INVITE
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select

from shopitnear.models import DeliveryWindow, Store


@pytest.fixture
def running_app(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while thread.is_alive() and not server.started and monotonic() < deadline:
                sleep(0.05)
            assert server.started, "Local test app did not start."
            yield url
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def test_resident_order_to_delivered_in_two_browser_contexts(running_app, app, clock):
    channel = os.environ.get(
        "SHOPITNEAR_BROWSER_CHANNEL", "chrome" if sys.platform == "win32" else ""
    )
    evidence = os.environ.get("SHOPITNEAR_EVIDENCE_DIR")
    external_requests = []
    app.state.settings.local_demo = True
    with app.state.sessions.begin() as db:
        store_id = db.scalar(select(Store.id))
        later = DeliveryWindow(
            store_id=store_id,
            starts_at=clock() + timedelta(days=1),
            ends_at=clock() + timedelta(days=1, hours=1),
        )
        db.add(later)
        db.flush()
        later_id = later.id

    def only_local(route):
        if route.request.url.startswith(f"{running_app}/"):
            route.continue_()
        else:
            external_requests.append(route.request.url)
            route.abort()

    def capture(page, name):
        if evidence:
            folder = Path(evidence)
            folder.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=folder / name, full_page=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel or None)
        resident = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True)
        counter = browser.new_context(viewport={"width": 1024, "height": 768})
        resident.route("**/*", only_local)
        counter.route("**/*", only_local)
        resident_page = resident.new_page()
        counter_page = counter.new_page()

        resident_page.goto(f"{running_app}/invite/{INVITE}")
        resident_page.get_by_role("button", name="Open the shop").click()
        expect(resident_page.get_by_role("heading", name="Order groceries")).to_be_visible()
        expect(resident_page.get_by_text("Flat 101")).to_be_visible()
        expect(resident_page.get_by_text("Free delivery")).to_be_visible()
        capture(resident_page, "01-storefront.png")

        search = resident_page.get_by_role("searchbox")
        search.fill("unknown product")
        expect(resident_page.get_by_role("status")).to_have_text("No products match your search.")
        expect(resident_page.get_by_role("spinbutton")).to_have_count(0)
        search.fill("milk")
        expect(resident_page.get_by_role("spinbutton")).to_have_count(1)
        resident_page.get_by_role("spinbutton", name="Toned milk quantity").fill("2")
        search.fill("egg")
        search.clear()
        expect(resident_page.get_by_role("spinbutton", name="Toned milk quantity")).to_have_value(
            "2"
        )
        resident_page.get_by_role("button", name="Review basket").click()
        expect(resident_page.get_by_role("heading", name="Review your order")).to_be_visible()
        resident_page.get_by_label("Delivery date and time").select_option(str(later_id))
        expect(resident_page.locator("#checkout-window-preview")).to_contain_text("24 Dec")
        expect(resident_page.get_by_role("button", name="Use selected time")).to_have_count(0)
        expect(resident_page.get_by_label("Delivery date and time")).to_have_value(str(later_id))
        resident_page.get_by_role("link", name="हिन्दी").click()
        expect(resident_page.locator("html")).to_have_attribute("lang", "hi")
        expect(resident_page.get_by_role("heading", name="अपना ऑर्डर देखें")).to_be_visible()
        expect(resident_page.get_by_label("डिलीवरी की तारीख और समय")).to_have_value(str(later_id))
        expect(resident_page.locator("#checkout-window-preview")).to_contain_text("24 दिसंबर")
        capture(resident_page, "02-hindi-checkout.png")
        resident_page.get_by_role("link", name="English").click()
        expect(resident_page.locator("html")).to_have_attribute("lang", "en")
        resident_page.get_by_label("Your name").fill("Demo Resident")
        resident_page.get_by_label("Mobile number").fill("1")
        resident_page.get_by_label("Mobile number").press("Enter")
        notice = resident_page.get_by_role("alert")
        expect(notice).to_be_focused()
        resident_page.keyboard.press("Tab")
        expect(notice.get_by_role("link")).to_be_focused()
        resident_page.keyboard.press("Enter")
        expect(resident_page.get_by_label("Mobile number")).to_be_focused()
        expect(resident_page.get_by_label("Mobile number")).to_have_attribute(
            "aria-invalid", "true"
        )
        expect(resident_page.get_by_label("Your name")).to_have_value("Demo Resident")
        resident_page.get_by_label("Mobile number").fill("9999999999")
        resident_page.get_by_role("button", name="Request order").click()
        expect(resident_page.locator("#order-status")).to_have_text("Requested")
        expect(resident_page.get_by_text("₹56", exact=True)).to_have_count(2)
        receipt_link = resident_page.url
        capture(resident_page, "03-requested.png")

        counter_page.goto(f"{running_app}/staff/sign-in")
        counter_page.get_by_role("button", name="Open demo counter").click()
        expect(counter_page.get_by_role("heading", name="Delivery queue")).to_be_visible()
        expect(counter_page.get_by_text("2 × Toned milk", exact=True)).to_be_visible()
        counter_page.get_by_role("link", name="Edit and confirm").click()
        counter_page.get_by_label("Delivery date and time").select_option(index=0)
        counter_page.get_by_role("spinbutton", name="Toned milk quantity").fill("1")
        counter_page.get_by_role("button", name="Review changes").click()
        counter_page.get_by_role("checkbox", name="The resident agreed to these changes").check()
        counter_page.get_by_role("button", name="Confirm updated order").click()
        expect(counter_page.get_by_role("heading", name="Tower A", exact=True)).to_be_visible()
        capture(counter_page, "04-counter-confirmed.png")

        expect(resident_page.locator("#order-status")).to_have_text("Confirmed", timeout=12_000)
        assert resident_page.url == receipt_link
        expect(resident_page.get_by_text("Updated by the store")).to_be_visible()
        expect(resident_page.get_by_text("1 × Toned milk")).to_be_visible()
        expect(resident_page.get_by_text("₹28", exact=True)).to_have_count(2)
        capture(resident_page, "05-updated-receipt.png")

        counter_page.get_by_role("link", name="Log manual order").click()
        counter_page.get_by_label("Order source").select_option("WhatsApp")
        counter_page.get_by_label("Tower", exact=True).fill("Tower B")
        counter_page.get_by_label("Flat", exact=True).fill("202")
        counter_page.get_by_label("Shopping list").fill("2 bread\n1 atta")
        capture(counter_page, "06-manual-order.png")
        counter_page.get_by_role("button", name="Log confirmed order").click()
        expect(counter_page.get_by_text("2 bread 1 atta", exact=True)).to_be_visible()

        clock.advance(minutes=15)
        counter_page.reload()
        counter_page.get_by_role("checkbox", name=re.compile(r"Mark missed.*Flat 101")).check()
        counter_page.get_by_role("button", name="Close delivery run").click()
        expect(counter_page.get_by_text("Run closed")).to_be_visible()
        expect(counter_page.get_by_text("Delivered", exact=True)).to_be_visible()
        missed = counter_page.get_by_role("region", name="Missed deliveries")
        expect(missed.get_by_text("Flat 101", exact=False)).to_be_visible()
        expect(resident_page.locator("#order-status")).to_have_text("Missed", timeout=12_000)
        capture(counter_page, "07-missed-counter.png")
        capture(resident_page, "08-missed-receipt.png")
        missed.get_by_label("New delivery window").select_option(str(later_id))
        missed.get_by_role("button", name="Reschedule").click()
        expect(missed).to_have_count(0)
        expect(resident_page.locator("#order-status")).to_have_text("Confirmed", timeout=12_000)
        expect(resident_page.locator(".window")).to_contain_text("24 Dec")

        clock.advance(minutes=24 * 60 - 15)
        counter_page.reload()
        counter_page.get_by_role("button", name="Close delivery run").click()
        expect(resident_page.locator("#order-status")).to_have_text("Delivered", timeout=12_000)
        assert resident_page.url == receipt_link
        capture(resident_page, "09-delivered.png")
        resident_page.get_by_role("button", name="Order again").click()
        expect(resident_page.get_by_role("heading", name="Order groceries")).to_be_visible()
        assert resident_page.url.endswith("/shop")
        expect(resident_page.get_by_role("spinbutton", name="Toned milk quantity")).to_have_value(
            "0"
        )
        assert not external_requests
        browser.close()
