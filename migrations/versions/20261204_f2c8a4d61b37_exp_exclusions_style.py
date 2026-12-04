"""exp : salons/rôles exclus + style de la carte /exp level

Revision ID: f2c8a4d61b37
Revises: e5b1c7a29d40
Create Date: 2026-12-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'f2c8a4d61b37'
down_revision: Union[str, None] = 'e5b1c7a29d40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Aucune exclusion et style « classique » pour les serveurs existants : rien ne change.
    op.add_column('exp_configs', sa.Column('excluded_channel_ids', sa.JSON(), server_default='[]', nullable=False))
    op.add_column('exp_configs', sa.Column('excluded_role_ids', sa.JSON(), server_default='[]', nullable=False))
    op.add_column('exp_configs', sa.Column('card_style', sa.String(length=16), server_default='classic', nullable=False))
    # Classement trié en base.
    op.create_index('ix_exp_users_guild_total', 'exp_users', ['guild_id', 'total_exp'])


def downgrade() -> None:
    op.drop_index('ix_exp_users_guild_total', table_name='exp_users')
    op.drop_column('exp_configs', 'card_style')
    op.drop_column('exp_configs', 'excluded_role_ids')
    op.drop_column('exp_configs', 'excluded_channel_ids')
