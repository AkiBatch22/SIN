"""Add delivery-window intake and original/accepted order snapshots."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "delivery_windows",
        sa.Column("accepting_orders", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_table(
        "order_adjustments",
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("orders.id"), primary_key=True),
        sa.Column("staff_id", sa.Integer(), sa.ForeignKey("staff_members.id"), nullable=False),
        sa.Column("agreed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("original", postgresql.JSONB(), nullable=False),
        sa.Column("revised", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("order_adjustments")
    op.drop_column("delivery_windows", "accepting_orders")
