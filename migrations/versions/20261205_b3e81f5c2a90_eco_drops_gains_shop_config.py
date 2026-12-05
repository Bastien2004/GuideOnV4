"""eco : gains par activité, personnalisation du shop, drops, origine des achats

Revision ID: b3e81f5c2a90
Revises: a7d3e9c1f428
Create Date: 2026-12-05

- eco_configs : money_per_message / money_per_voice_minute (0 = désactivé),
  shop_title / shop_description / shop_color / shop_image_url (NULL = GuideOn).
- eco_purchases.source : "shop" (achat), "admin" (/eco inv_admin), "drop" (/eco drop).
- eco_activity_totals : argent gagné par activité, total par serveur et par jour.
- eco_drops + eco_drop_claims : /eco drop.
- Nouveau type 'drop' de eco_transaction_type : rien à faire (VARCHAR(16) sans CHECK).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'b3e81f5c2a90'
down_revision: Union[str, None] = 'a7d3e9c1f428'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('eco_configs', sa.Column('money_per_message', sa.Integer(), server_default='0', nullable=False))
    op.add_column('eco_configs', sa.Column('money_per_voice_minute', sa.Integer(), server_default='0', nullable=False))
    op.add_column('eco_configs', sa.Column('shop_title', sa.String(length=100), nullable=True))
    op.add_column('eco_configs', sa.Column('shop_description', sa.String(length=1000), nullable=True))
    op.add_column('eco_configs', sa.Column('shop_color', sa.Integer(), nullable=True))
    op.add_column('eco_configs', sa.Column('shop_image_url', sa.String(length=512), nullable=True))

    op.add_column('eco_purchases', sa.Column('source', sa.String(length=16), server_default='shop', nullable=False))

    op.create_table(
        'eco_activity_totals',
        sa.Column('guild_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('message_amount', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('voice_amount', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('guild_id', 'day'),
    )

    op.create_table(
        'eco_drops',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('guild_id', sa.BigInteger(), nullable=False),
        sa.Column('channel_id', sa.BigInteger(), nullable=False),
        sa.Column('message_id', sa.BigInteger(), nullable=True),
        sa.Column('created_by', sa.BigInteger(), nullable=False),
        sa.Column('reward_type', sa.String(length=16), nullable=False),
        sa.Column('amount', sa.BigInteger(), nullable=True),
        sa.Column('item_id', sa.Integer(), nullable=True),
        sa.Column('item_name', sa.String(length=50), nullable=True),
        sa.Column('item_emoji', sa.String(length=64), nullable=True),
        sa.Column('winners_max', sa.Integer(), server_default='1', nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('end_reason', sa.String(length=16), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_eco_drops_open', 'eco_drops', ['ended_at', 'expires_at'])

    op.create_table(
        'eco_drop_claims',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('drop_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('drop_id', 'user_id', name='uq_eco_drop_claim'),
    )
    op.create_index('ix_eco_drop_claims_drop', 'eco_drop_claims', ['drop_id'])


def downgrade() -> None:
    op.drop_index('ix_eco_drop_claims_drop', table_name='eco_drop_claims')
    op.drop_table('eco_drop_claims')
    op.drop_index('ix_eco_drops_open', table_name='eco_drops')
    op.drop_table('eco_drops')
    op.drop_table('eco_activity_totals')
    op.drop_column('eco_purchases', 'source')
    for col in ('shop_image_url', 'shop_color', 'shop_description', 'shop_title',
                'money_per_voice_minute', 'money_per_message'):
        op.drop_column('eco_configs', col)
