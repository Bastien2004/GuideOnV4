"""autorole : checked_at (rattrapage des arrivées pendant une coupure du bot)

Revision ID: e5b1c7a29d40
Revises: d8a3f05b1e92
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'e5b1c7a29d40'
down_revision: Union[str, None] = 'd8a3f05b1e92'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # NULL pour les configs existantes : pas de rattrapage automatique tant
    # que le bot n'a pas tourné une fois avec cette version (le script
    # scripts/fix_autorole_missing.py traite les anciens oublis).
    op.add_column('autorole_configs', sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('autorole_configs', 'checked_at')
