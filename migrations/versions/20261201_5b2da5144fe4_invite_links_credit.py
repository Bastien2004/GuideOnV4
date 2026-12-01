"""invitations : crédit unique par membre (credited_inviter_id / credited_at)

Revision ID: 5b2da5144fe4
Revises: e14e384015c7
Create Date: 2026-12-01

Audit du système d'invitations (2026-12-01), failles n°1 et n°4 :

- n°1 : un même membre qui partait (après plus de 24 h) puis revenait était
  recrédité à son inviteur à chaque retour. `credited_inviter_id` mémorise
  désormais le crédit "vivant" du membre : tant qu'il est renseigné, aucun
  retour ne recrédite personne.
- n°4 : la fenêtre de pénalité "left" (24 h) se basait sur `updated_at`, qui
  n'est pas rafraîchi quand un retour ne modifie aucune valeur. `credited_at`
  porte maintenant explicitement la date du crédit.

Backfill : chaque lien qui a aujourd'hui rapporté un point encore en vigueur
(inviteur connu, pas un compte récent, pas déjà pénalisé) reçoit son crédit
vivant, daté de sa dernière mise à jour (meilleure approximation disponible
de la date d'arrivée). Ainsi, les membres déjà comptés ne seront pas
recomptés à leur prochain retour, et les totaux existants ne bougent pas.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = '5b2da5144fe4'
down_revision: Union[str, None] = 'e14e384015c7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'invite_links',
        sa.Column('credited_inviter_id', sa.BigInteger(), nullable=True),
    )
    op.add_column(
        'invite_links',
        sa.Column('credited_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE invite_links
        SET credited_inviter_id = inviter_id,
            credited_at = updated_at
        WHERE inviter_id IS NOT NULL
          AND is_fake = false
          AND counted_left = false
        """
    )


def downgrade() -> None:
    op.drop_column('invite_links', 'credited_at')
    op.drop_column('invite_links', 'credited_inviter_id')
