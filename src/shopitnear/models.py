from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shopitnear.db import Base


class OrderState(StrEnum):
    REQUESTED = "Requested"
    CONFIRMED = "Confirmed"
    DELIVERED = "Delivered"
    CANCELLED = "Cancelled"


class OrderSource(StrEnum):
    WEB = "Web"
    INTERCOM = "Intercom"
    WHATSAPP = "WhatsApp"


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (
        CheckConstraint("fee_paise >= 0", name="ck_store_fee"),
        CheckConstraint("minimum_paise >= 0", name="ck_store_minimum"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    society: Mapped[str] = mapped_column(String(120))
    fee_paise: Mapped[int]
    minimum_paise: Mapped[int]


class Household(Base):
    __tablename__ = "households"
    __table_args__ = (UniqueConstraint("store_id", "tower", "flat"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"))
    tower: Mapped[str] = mapped_column(String(60))
    flat: Mapped[str] = mapped_column(String(30))
    store: Mapped[Store] = relationship()


class Invitation(Base):
    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id"), index=True)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    active: Mapped[bool] = mapped_column(default=True)
    household: Mapped[Household] = relationship()


class StaffMember(Base):
    __tablename__ = "staff_members"
    __table_args__ = (UniqueConstraint("store_id", "username"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"))
    username: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(default=True)
    store: Mapped[Store] = relationship()


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("store_id", "sku"),
        CheckConstraint("price_paise >= 0", name="ck_product_price"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"))
    sku: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    unit: Mapped[str] = mapped_column(String(40))
    price_paise: Mapped[int]
    available: Mapped[bool] = mapped_column(default=True)


class DeliveryWindow(Base):
    __tablename__ = "delivery_windows"
    __table_args__ = (
        UniqueConstraint("store_id", "starts_at"),
        CheckConstraint("ends_at > starts_at", name="ck_window_duration"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepting_orders: Mapped[bool] = mapped_column(default=True, server_default=true())


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("household_id", "submission_id"),
        CheckConstraint(
            "state IN ('Requested', 'Confirmed', 'Delivered', 'Cancelled')",
            name="ck_order_state",
        ),
        CheckConstraint("subtotal_paise >= 0 AND fee_paise >= 0", name="ck_order_amounts"),
        CheckConstraint(
            "(source = 'Web' AND shopping_list IS NULL) OR "
            "(source IN ('Intercom', 'WhatsApp') AND shopping_list IS NOT NULL)",
            name="ck_order_source_list",
        ),
        Index("ix_order_store_window_state", "store_id", "window_id", "state"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id"))
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"))
    window_id: Mapped[int] = mapped_column(ForeignKey("delivery_windows.id"))
    submission_id: Mapped[UUID]
    submission_digest: Mapped[str] = mapped_column(String(64))
    resident_name: Mapped[str] = mapped_column(String(80))
    mobile: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(12), default=OrderSource.WEB, server_default="Web")
    shopping_list: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(12), default=OrderState.REQUESTED)
    subtotal_paise: Mapped[int]
    fee_paise: Mapped[int]
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    household: Mapped[Household] = relationship()
    store: Mapped[Store] = relationship()
    window: Mapped[DeliveryWindow] = relationship()
    lines: Mapped[list["OrderLine"]] = relationship(
        order_by="OrderLine.id", cascade="all, delete-orphan"
    )
    adjustment: Mapped["OrderAdjustment | None"] = relationship()


class OrderLine(Base):
    __tablename__ = "order_lines"
    __table_args__ = (
        UniqueConstraint("order_id", "product_id"),
        CheckConstraint("quantity > 0 AND unit_price_paise >= 0", name="ck_line_values"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    name: Mapped[str] = mapped_column(String(120))
    unit: Mapped[str] = mapped_column(String(40))
    unit_price_paise: Mapped[int]
    quantity: Mapped[int]


class OrderAdjustment(Base):
    __tablename__ = "order_adjustments"

    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"), primary_key=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff_members.id"))
    agreed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    original: Mapped[dict] = mapped_column(JSONB)
    revised: Mapped[dict] = mapped_column(JSONB)


class DeliveryRun(Base):
    __tablename__ = "delivery_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    window_id: Mapped[int] = mapped_column(ForeignKey("delivery_windows.id"), unique=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window: Mapped[DeliveryWindow] = relationship()


class DeliveryAttempt(Base):
    __tablename__ = "delivery_attempts"
    __table_args__ = (
        UniqueConstraint("run_id", "order_id"),
        CheckConstraint("delivered_at IS NULL OR missed_at IS NULL", name="ck_attempt_outcome"),
        Index(
            "uq_one_open_attempt_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("delivered_at IS NULL AND missed_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("delivery_runs.id"))
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"), index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    order: Mapped[Order] = relationship()
