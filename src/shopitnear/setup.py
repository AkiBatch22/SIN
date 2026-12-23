from argparse import ArgumentParser
from datetime import datetime, timedelta
from secrets import token_urlsafe

from sqlalchemy import select
from sqlalchemy.orm import Session

from shopitnear.access import DEMO_STORE_SLUG, DEMO_USERNAME, invitation_digest, passwords
from shopitnear.config import Settings
from shopitnear.db import make_engine, sessions
from shopitnear.models import DeliveryWindow, Household, Invitation, Product, StaffMember, Store
from shopitnear.orders import upcoming_windows, utc_now

DEMO_PRODUCTS = (
    ("milk", "Toned milk", "500 ml", 2800),
    ("bread", "Whole wheat bread", "400 g", 4500),
    ("eggs", "Farm eggs", "6 pcs", 5400),
)


def seed_demo(
    db: Session,
    *,
    token: str,
    password: str,
    now: datetime,
    window_minutes: int,
    window_count: int = 1,
) -> None:
    store = db.scalar(select(Store).where(Store.slug == DEMO_STORE_SLUG))
    if store is None:
        store = Store(
            slug=DEMO_STORE_SLUG,
            name="Dahiya Traders",
            society="Suncity Heights",
            fee_paise=0,
            minimum_paise=0,
        )
        db.add(store)
        db.flush()

    household = db.scalar(
        select(Household).where(
            Household.store_id == store.id, Household.tower == "Tower A", Household.flat == "101"
        )
    )
    if household is None:
        household = Household(store_id=store.id, tower="Tower A", flat="101")
        db.add(household)
        db.flush()

    digest = invitation_digest(token)
    invitation = db.scalar(select(Invitation).where(Invitation.token_digest == digest))
    if invitation is None:
        db.add(Invitation(household_id=household.id, token_digest=digest))
    member = db.scalar(
        select(StaffMember).where(
            StaffMember.store_id == store.id, StaffMember.username == DEMO_USERNAME
        )
    )
    if member is None:
        db.add(
            StaffMember(
                store_id=store.id, username=DEMO_USERNAME, password_hash=passwords.hash(password)
            )
        )

    existing_skus = set(db.scalars(select(Product.sku).where(Product.store_id == store.id)))
    for sku, name, unit, price in DEMO_PRODUCTS:
        if sku not in existing_skus:
            db.add(Product(store_id=store.id, sku=sku, name=name, unit=unit, price_paise=price))

    available = upcoming_windows(db, store.id, now, limit=window_count)
    start = (
        available[-1].starts_at + timedelta(days=1)
        if available
        else now + timedelta(minutes=window_minutes)
    )
    for _ in range(window_count - len(available)):
        db.add(
            DeliveryWindow(store_id=store.id, starts_at=start, ends_at=start + timedelta(hours=1))
        )
        start += timedelta(days=1)


def main() -> None:
    parser = ArgumentParser(description="Seed one local ShopitNear demo household.")
    parser.add_argument("--window-minutes", type=int, default=15)
    args = parser.parse_args()
    if not 1 <= args.window_minutes <= 1440:
        parser.error("--window-minutes must be between 1 and 1440")
    settings = Settings()
    if not settings.demo_invite or (not settings.local_demo and not settings.demo_password):
        parser.error(
            "Set the demo invitation and enable local demo mode or set a counter password."
        )
    engine = make_engine(settings.database_url)
    try:
        with sessions(engine).begin() as db:
            seed_demo(
                db,
                token=settings.demo_invite,
                password=settings.demo_password or token_urlsafe(32),
                now=utc_now(),
                window_minutes=args.window_minutes,
                window_count=3,
            )
    finally:
        engine.dispose()
    print("Dahiya Traders demo seeded. See .env for the local invitation.")
