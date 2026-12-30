"""boutique : abonnements (origine, payeur, fin) + journal

Revision ID: d4f7a1c83e60
Revises: b3e81f5c2a90
Create Date: 2026-12-24

- shop_subscriptions : pourquoi un accès existe (payé, offert, inclus VIP…) et jusqu'à quand.
- shop_events : journal des changements.
- Chaque accès déjà présent dans shop_entries reçoit une ligne « historique » sans date
  de fin : PERSONNE ne perd son accès avec cette migration. shop_entries n'est pas modifiée.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'd4f7a1c83e60'
down_revision: Union[str, None] = 'b3e81f5c2a90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'shop_subscriptions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('discord_id', sa.String(length=32), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('reference', sa.String(length=128), nullable=True),
        sa.Column('payer_id', sa.String(length=32), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reminded_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('end_reason', sa.String(length=64), nullable=True),
        sa.Column('granted_by', sa.String(length=32), nullable=True),
        sa.Column('note', sa.String(length=200), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('reference', name='uq_shop_subscription_reference'),
    )
    op.create_index('ix_shop_subscription_target', 'shop_subscriptions', ['role', 'discord_id'])
    op.create_index('ix_shop_subscription_open', 'shop_subscriptions', ['ended_at', 'expires_at'])
    op.create_index('ix_shop_subscription_payer', 'shop_subscriptions', ['payer_id'])

    op.create_table(
        'shop_events',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('action', sa.String(length=24), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('discord_id', sa.String(length=32), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('reference', sa.String(length=128), nullable=True),
        sa.Column('payer_id', sa.String(length=32), nullable=True),
        sa.Column('actor_id', sa.String(length=32), nullable=True),
        sa.Column('detail', sa.String(length=200), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_shop_event_target', 'shop_events', ['discord_id', 'id'])

    # Reprise de l'existant : même rôle, même identifiant, même date d'ajout.
    op.execute(
        "INSERT INTO shop_subscriptions (role, discord_id, source, created_at, updated_at) "
        "SELECT role, discord_id, 'historique', created_at, updated_at FROM shop_entries"
    )


def downgrade() -> None:
    op.drop_index('ix_shop_event_target', table_name='shop_events')
    op.drop_table('shop_events')
    op.drop_index('ix_shop_subscription_payer', table_name='shop_subscriptions')
    op.drop_index('ix_shop_subscription_open', table_name='shop_subscriptions')
    op.drop_index('ix_shop_subscription_target', table_name='shop_subscriptions')
    op.drop_table('shop_subscriptions')