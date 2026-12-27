"""create TomatoX schema

Revision ID: 3db3c29a6717
Revises: 20261224
Create Date: 2026-12-24 22:14:10.546031
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = '3db3c29a6717'
down_revision: Union[str, None] = '20261224'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
