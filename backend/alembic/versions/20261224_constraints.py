"""add dispatch and assignment constraints

Revision ID: 20261224_constraints
Revises: 3db3c29a6717
"""
from alembic import op
import sqlalchemy as sa

revision = "20261224_constraints"
down_revision = "3db3c29a6717"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing_checks = {
        constraint["name"]
        for constraint in sa.inspect(bind).get_check_constraints("riders")
    }
    if bind.dialect.name != "sqlite" and "ck_rider_capacity_limit" not in existing_checks:
        op.create_check_constraint(
            "ck_rider_capacity_limit",
            "riders",
            "active_order_count <= capacity",
        )
    op.create_index(
        "ix_orders_status_created",
        "orders",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_payment_events_order",
        "payment_events",
        ["order_id"],
        unique=False,
    )
    op.create_index(
        "ix_order_events_order_created",
        "order_events",
        ["order_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_assignments_rider_status",
        "assignments",
        ["rider_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_assignments_rider_status", table_name="assignments")
    op.drop_index("ix_order_events_order_created", table_name="order_events")
    op.drop_index("ix_payment_events_order", table_name="payment_events")
    op.drop_index("ix_orders_status_created", table_name="orders")
    bind = op.get_bind()
    existing_checks = {
        constraint["name"]
        for constraint in sa.inspect(bind).get_check_constraints("riders")
    }
    if bind.dialect.name != "sqlite" and "ck_rider_capacity_limit" in existing_checks:
        op.drop_constraint("ck_rider_capacity_limit", "riders", type_="check")
