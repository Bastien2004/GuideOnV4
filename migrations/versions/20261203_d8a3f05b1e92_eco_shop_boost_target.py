"""eco shop : cible des boosts (daily / exp)

Revision ID: d8a3f05b1e92
Revises: c41d9e7f2a65
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'd8a3f05b1e92'
down_revision: Union[str, None] = 'c41d9e7f2a65'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Les boosts existants étaient tous des boosts du daily.
    op.add_column('eco_shop_items', sa.Column('boost_target', sa.String(length=16), server_default='daily', nullable=False))
    op.add_column('eco_purchases', sa.Column('boost_target', sa.String(length=16), server_default='daily', nullable=False))


def downgrade() -> None:
    op.drop_column('eco_purchases', 'boost_target')
    op.drop_column('eco_shop_items', 'boost_target')
