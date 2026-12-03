"""eco v2 : monnaie personnalisable, salon de logs, index du classement

Revision ID: 3e7c51a0b9d4
Revises: f159de5de959
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = '3e7c51a0b9d4'
down_revision: Union[str, None] = 'f159de5de959'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Les serveurs existants gardent l'affichage actuel : "Dollars" / "$".
    op.add_column('eco_configs', sa.Column('currency_name', sa.String(length=32), server_default='Dollars', nullable=False))
    op.add_column('eco_configs', sa.Column('currency_symbol', sa.String(length=64), server_default='$', nullable=False))
    op.add_column('eco_configs', sa.Column('log_channel_id', sa.BigInteger(), nullable=True))
    op.create_index('ix_eco_accounts_guild_balance', 'eco_accounts', ['guild_id', 'balance'])
    # La nouvelle valeur 'member_left' de eco_transaction_type ne demande
    # rien : colonne VARCHAR(16) sans contrainte CHECK (native_enum=False).


def downgrade() -> None:
    op.drop_index('ix_eco_accounts_guild_balance', table_name='eco_accounts')
    op.drop_column('eco_configs', 'log_channel_id')
    op.drop_column('eco_configs', 'currency_symbol')
    op.drop_column('eco_configs', 'currency_name')
