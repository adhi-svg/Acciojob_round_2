"""Enforce one pending rider offer per order and index reservations.

Revision ID: 20261224_pending_offer_reservation
Revises: 20261224_constraints
"""
from alembic import op
import sqlalchemy as sa

revision = "20261224_pending_offer_reservation"
down_revision = "20261224_constraints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text(
            "ALTER TABLE alembic_version "
            "ALTER COLUMN version_num TYPE VARCHAR(255)"
        ))
    pending_duplicates = bind.execute(sa.text(
        "SELECT order_id FROM rider_offers "
        "WHERE status = 'PENDING' GROUP BY order_id HAVING COUNT(*) > 1"
    )).first()
    if pending_duplicates:
        raise RuntimeError(
            "Cannot enforce one pending offer per order; "
            f"order {pending_duplicates[0]} has multiple pending offers"
        )

    existing_indexes = {index["name"] for index in sa.inspect(bind).get_indexes("rider_offers")}
    if "uq_rider_offer_pending" in existing_indexes:
        op.drop_index("uq_rider_offer_pending", table_name="rider_offers")
    op.create_index(
        "uq_rider_offer_pending",
        "rider_offers",
        ["order_id"],
        unique=True,
        sqlite_where=sa.text("status = 'PENDING'"),
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    if "ix_rider_pending_reservations" not in existing_indexes:
        op.create_index(
            "ix_rider_pending_reservations",
            "rider_offers",
            ["rider_id", "status", "expires_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    existing_indexes = {index["name"] for index in sa.inspect(bind).get_indexes("rider_offers")}
    if "ix_rider_pending_reservations" in existing_indexes:
        op.drop_index("ix_rider_pending_reservations", table_name="rider_offers")
    if "uq_rider_offer_pending" in existing_indexes:
        op.drop_index("uq_rider_offer_pending", table_name="rider_offers")
    op.create_index(
        "uq_rider_offer_pending",
        "rider_offers",
        ["order_id", "rider_id"],
        unique=True,
        sqlite_where=sa.text("status = 'PENDING'"),
        postgresql_where=sa.text("status = 'PENDING'"),
    )
