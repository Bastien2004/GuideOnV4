"""giveaway : bouton de participation, participations bonus, historique des tirages

Revision ID: f159de5de959
Revises: 5b2da5144fe4
Create Date: 2026-12-01

- entry_mode : "button" pour les nouveaux giveaways, "reaction" pour ceux
  qui existent déjà (ils gardent la réaction 🎉 jusqu'à leur fin) ;
- bonus_entries : participations bonus par rôle ;
- winners_history : historique des tirages (initial, rerolls, annulation) ;
- index (ended, end_time) pour la boucle de clôture.

La condition "âge du compte Discord" est stockée dans la colonne JSON
`requirements` existante : pas de colonne dédiée.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'f159de5de959'
down_revision: Union[str, None] = '5b2da5144fe4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'giveaways',
        sa.Column('entry_mode', sa.String(length=16), server_default='reaction', nullable=False),
    )
    op.add_column(
        'giveaways',
        sa.Column('bonus_entries', sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
    )
    op.add_column(
        'giveaways',
        sa.Column('winners_history', sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
    )
    op.create_index('ix_giveaways_ended_end_time', 'giveaways', ['ended', 'end_time'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_giveaways_ended_end_time', table_name='giveaways')
    op.drop_column('giveaways', 'winners_history')
    op.drop_column('giveaways', 'bonus_entries')
    op.drop_column('giveaways', 'entry_mode')
