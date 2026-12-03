"""eco pay : dons entre membres (/eco pay)

Revision ID: 8b2f6d14c3a7
Revises: 3e7c51a0b9d4
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = '8b2f6d14c3a7'
down_revision: Union[str, None] = '3e7c51a0b9d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Dons activés par défaut sur tous les serveurs (désactivables dans /eco config).
    op.add_column('eco_configs', sa.Column('pay_enabled', sa.Boolean(), server_default=sa.true(), nullable=False))
    # Autre membre d'un don (receveur / envoyeur). Les nouvelles valeurs
    # 'transfer_out' / 'transfer_in' de eco_transaction_type ne demandent
    # rien : VARCHAR(16) sans contrainte CHECK (native_enum=False).
    op.add_column('eco_transaction_logs', sa.Column('counterparty_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('eco_transaction_logs', 'counterparty_id')
    op.drop_column('eco_configs', 'pay_enabled')
