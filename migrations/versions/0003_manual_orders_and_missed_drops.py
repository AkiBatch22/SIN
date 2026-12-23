"""Add manual order sources and missed delivery outcomes."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "orders", sa.Column("source", sa.String(12), nullable=False, server_default="Web")
    )
    op.add_column("orders", sa.Column("shopping_list", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_order_source_list",
        "orders",
        "(source = 'Web' AND shopping_list IS NULL) OR "
        "(source IN ('Intercom', 'WhatsApp') AND shopping_list IS NOT NULL)",
    )
    op.add_column(
        "delivery_attempts", sa.Column("missed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "ck_attempt_outcome", "delivery_attempts", "delivered_at IS NULL OR missed_at IS NULL"
    )
    op.create_index(
        "uq_one_open_attempt_per_order",
        "delivery_attempts",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("delivered_at IS NULL AND missed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_one_open_attempt_per_order", table_name="delivery_attempts")
    op.drop_constraint("ck_attempt_outcome", "delivery_attempts", type_="check")
    op.drop_column("delivery_attempts", "missed_at")
    op.drop_constraint("ck_order_source_list", "orders", type_="check")
    op.drop_column("orders", "shopping_list")
    op.drop_column("orders", "source")
