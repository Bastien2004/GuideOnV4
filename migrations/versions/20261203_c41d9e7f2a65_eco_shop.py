"""eco shop : boutique (/eco shop, /eco inventaire, /eco articles)

Revision ID: c41d9e7f2a65
Revises: 8b2f6d14c3a7
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'c41d9e7f2a65'
down_revision: Union[str, None] = '8b2f6d14c3a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ITEM_TYPE = sa.Enum('role', 'temp_role', 'item', 'boost', name='eco_shop_item_type', native_enum=False, length=16)


def upgrade() -> None:
    op.create_table(
        'eco_shop_items',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('guild_id', sa.BigInteger(), nullable=False),
        sa.Column('name', sa.String(length=50), nullable=False),
        sa.Column('description', sa.String(length=200), nullable=True),
        sa.Column('emoji', sa.String(length=64), nullable=True),
        sa.Column('price', sa.BigInteger(), nullable=False),
        sa.Column('type', _ITEM_TYPE, nullable=False),
        sa.Column('role_id', sa.BigInteger(), nullable=True),
        sa.Column('duration_seconds', sa.Integer(), nullable=True),
        sa.Column('multiplier', sa.Integer(), nullable=True),
        sa.Column('usable', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('stock', sa.Integer(), nullable=True),
        sa.Column('per_member_limit', sa.Integer(), nullable=True),
        sa.Column('required_role_id', sa.BigInteger(), nullable=True),
        sa.Column('enabled', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_eco_shop_items_guild', 'eco_shop_items', ['guild_id'])

    op.create_table(
        'eco_purchases',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('guild_id', sa.BigInteger(), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('item_id', sa.Integer(), nullable=True),
        sa.Column('item_type', _ITEM_TYPE, nullable=False),
        sa.Column('item_name', sa.String(length=50), nullable=False),
        sa.Column('item_emoji', sa.String(length=64), nullable=True),
        sa.Column('price', sa.BigInteger(), nullable=False),
        sa.Column('role_id', sa.BigInteger(), nullable=True),
        sa.Column('multiplier', sa.Integer(), nullable=True),
        sa.Column('usable', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('end_reason', sa.String(length=16), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_eco_purchases_guild_user', 'eco_purchases', ['guild_id', 'user_id'])
    op.create_index('ix_eco_purchases_item_user', 'eco_purchases', ['item_id', 'user_id'])
    op.create_index('ix_eco_purchases_expiry', 'eco_purchases', ['ended_at', 'expires_at'])
    # Nouveaux types 'shop_purchase' / 'shop_refund' de eco_transaction_type :
    # rien à faire (VARCHAR(16) sans contrainte CHECK).


def downgrade() -> None:
    op.drop_index('ix_eco_purchases_expiry', table_name='eco_purchases')
    op.drop_index('ix_eco_purchases_item_user', table_name='eco_purchases')
    op.drop_index('ix_eco_purchases_guild_user', table_name='eco_purchases')
    op.drop_table('eco_purchases')
    op.drop_index('ix_eco_shop_items_guild', table_name='eco_shop_items')
    op.drop_table('eco_shop_items')
