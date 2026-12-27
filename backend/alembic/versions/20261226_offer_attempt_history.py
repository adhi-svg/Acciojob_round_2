"""Allow repeated terminal offer history for one rider and order."""
from alembic import op
import sqlalchemy as sa

revision = "20261226_offer_attempt_history"
down_revision = "20261224_pending_offer_reservation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        constraints = {
            item["name"]
            for item in sa.inspect(op.get_bind()).get_unique_constraints("rider_offers")
        }
        if "uq_offer_attempt" in constraints:
            op.drop_constraint("uq_offer_attempt", "rider_offers", type_="unique")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.create_unique_constraint(
            "uq_offer_attempt",
            "rider_offers",
            ["order_id", "rider_id", "status"],
        )
