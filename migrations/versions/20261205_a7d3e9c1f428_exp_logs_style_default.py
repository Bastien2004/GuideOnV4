"""exp : salon des logs EXP + style de carte « par défaut » (NULL)

Revision ID: a7d3e9c1f428
Revises: f2c8a4d61b37
Create Date: 2026-12-05

- exp_configs.log_channel_id : salon des logs EXP (NULL = pas de logs),
  distinct des logs de modération.
- exp_configs.card_style devient NULLable, sans valeur par défaut en base :
  NULL = style par défaut du moment (utils/exp_image.py::DEFAULT_STYLE,
  Noël). Les « classic » existants viennent tous de l'ancienne valeur par
  défaut (seule l'équipe dev pouvait choisir) : ils passent à NULL, donc au
  style Noël. Un style Noël / Minimal sombre déjà choisi est conservé.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers
revision: str = 'a7d3e9c1f428'
down_revision: Union[str, None] = 'f2c8a4d61b37'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('exp_configs', sa.Column('log_channel_id', sa.BigInteger(), nullable=True))
    with op.batch_alter_table('exp_configs') as batch:
        batch.alter_column('card_style', existing_type=sa.String(length=16), nullable=True,
                           server_default=None, existing_server_default='classic')
    op.execute("UPDATE exp_configs SET card_style = NULL WHERE card_style = 'classic'")


def downgrade() -> None:
    op.execute("UPDATE exp_configs SET card_style = 'classic' WHERE card_style IS NULL")
    with op.batch_alter_table('exp_configs') as batch:
        batch.alter_column('card_style', existing_type=sa.String(length=16), nullable=False,
                           server_default='classic')
    op.drop_column('exp_configs', 'log_channel_id')
