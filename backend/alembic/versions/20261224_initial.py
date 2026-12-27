"""initial TomatoX schema

Revision ID: 20261224
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "20261224"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.database import Base
    import app.models
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    from app.database import Base
    import app.models
    Base.metadata.drop_all(bind=op.get_bind())
