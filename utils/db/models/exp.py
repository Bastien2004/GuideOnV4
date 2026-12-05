"""
utils/db/models/exp.py — Modeles du systeme d'experience (EXP).

Remplace l'ancien stockage JSON V3 (config_exp_<guild>.json + exp_data_<guild>.json).

Deux tables :

- ExpConfig : 1 ligne par serveur (PK = guild_id). Config du systeme :
  active/desactive, gain par message, gain par minute de vocal, role
  boost et pourcentage de bonus. Equivalent de invite_configs.

- ExpUser : 1 ligne par (serveur, membre). Total d'EXP cumule du membre.
  Le niveau n'est jamais stocke : il est recalcule a la volee depuis
  total_exp via utils.managers.exp_manager (evite toute incoherence
  entre l'EXP stockee et le niveau affiche si la formule evolue).

Tous les IDs Discord (snowflakes) sont en BigInteger.
"""
from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Boolean, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from utils.db.base import Base, TimestampMixin

# Valeurs par defaut de la config (reprises de la V3).
DEFAULT_EXP_PER_MESSAGE = 10
DEFAULT_EXP_PER_VOICE_MINUTE = 2


class ExpConfig(Base, TimestampMixin):
    """Configuration du systeme d'experience pour un serveur."""

    __tablename__ = "exp_configs"

    # guild_id en PK : une seule config par serveur.
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    exp_per_message: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_EXP_PER_MESSAGE, nullable=False
    )
    exp_per_voice_minute: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_EXP_PER_VOICE_MINUTE, nullable=False
    )

    # Role donnant un bonus de gain d'EXP en pourcentage.
    boost_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    boost_percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Annonce de montee de niveau (2026-09, remplace l'ancien message
    # ephemere auto-supprime au bout de 8s dans le salon du message) :
    # desactivee par defaut, et meme quand activee elle ne fait rien tant
    # qu'aucun salon n'est configure (cf. utils.managers.exp_manager et
    # cogs/events/exp_listener.py::_notify_level_up).
    levelup_announce_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false"
    )
    levelup_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Exclusions (2026-12) : aucun gain d'EXP dans ces salons (messages et
    # vocal ; un fil hérite de son salon parent) ni pour les membres qui ont
    # un de ces rôles. Listes d'IDs (JSON).
    excluded_channel_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False, server_default="[]")
    excluded_role_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False, server_default="[]")

    # Style de la carte /exp level (cf. utils/exp_image.py::CARD_STYLES),
    # choisi dans /exp config par les serveurs Gold+. NULL = style par défaut
    # du moment (utils/exp_image.py::DEFAULT_STYLE, Noël pour l'instant) ;
    # un serveur qui n'est plus Gold+ repasse au style par défaut, son choix
    # reste enregistré et revient au réabonnement.
    card_style: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Salon des logs EXP (/exp gestion + configuration), distinct des logs
    # de modération. NULL = pas de logs.
    log_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    def to_dict(self) -> dict:
        """Representation dict de la config (cles stables pour la view/manager)."""
        return {
            "enabled": self.enabled,
            "exp_per_message": self.exp_per_message,
            "exp_per_voice_minute": self.exp_per_voice_minute,
            "boost_role_id": self.boost_role_id,
            "boost_percent": self.boost_percent,
            "levelup_announce_enabled": self.levelup_announce_enabled,
            "levelup_channel_id": self.levelup_channel_id,
            "excluded_channel_ids": list(self.excluded_channel_ids or []),
            "excluded_role_ids": list(self.excluded_role_ids or []),
            "card_style": self.card_style,
            "log_channel_id": self.log_channel_id,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<ExpConfig guild_id={self.guild_id} enabled={self.enabled} "
            f"per_message={self.exp_per_message} per_voice_min={self.exp_per_voice_minute} "
            f"boost_role_id={self.boost_role_id} boost_percent={self.boost_percent}>"
        )


class ExpUser(Base, TimestampMixin):
    """EXP cumulee d'un membre sur un serveur."""

    __tablename__ = "exp_users"

    # PK composite (guild_id, user_id) : une ligne par membre et par serveur.
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    total_exp: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        # Classement : tri des membres d'un serveur par EXP.
        Index("ix_exp_users_guild", "guild_id"),
        # Classement trié en base (ORDER BY total_exp DESC LIMIT n).
        Index("ix_exp_users_guild_total", "guild_id", "total_exp"),
    )

    def to_dict(self) -> dict:
        return {
            "guild_id": self.guild_id,
            "user_id": self.user_id,
            "total_exp": self.total_exp,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<ExpUser guild_id={self.guild_id} user_id={self.user_id} "
            f"total_exp={self.total_exp}>"
        )
