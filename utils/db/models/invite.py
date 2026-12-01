"""
utils/db/models/invite.py — Modèles du système d'invite tracking.

Remplace l'ancien stockage JSON V3 (config_invite_<guild>.json + invite_data_<guild>.json).

Trois tables :

- InviteConfig : 1 ligne par serveur (PK = guild_id). Config du système :
  activé/désactivé, rôle-récompense, seuil, et désormais l'annonce
  permanente "qui a invité qui" à l'arrivée (announce_*, Paul, 2026-09-28 :
  "Ajouter une configuration au système d'invite pour envoyer un message
  permanent de qui à invité la personne qui vient de rejoindre"). Équivalent
  de bienvenue_configs.

- InviteStat : 1 ligne par (serveur, membre). Compteurs d'invitations
  (regular / fake / bonus / left). Le `total` n'est PAS stocké : il est
  calculé (regular + bonus - left) pour éviter toute incohérence entre la
  somme et les composantes. `fake` est purement informatif depuis le
  2026-12-01 (voir InviteStat.total).

- InviteLink : 1 ligne par membre ayant rejoint le serveur. Mémorise QUI a
  invité ce membre (inviter_id), via quel code, et si le compte était considéré
  comme "fake" à l'arrivée. C'est cette table qui permet, au départ d'un membre,
  d'attribuer la pénalité "left" au VRAI inviteur (corrige le bug V3 qui
  l'attribuait au premier inviteur trouvé). Le flag `counted_left` garantit
  l'idempotence : on ne pénalise qu'une fois. Depuis le 2026-12-01,
  `credited_inviter_id`/`credited_at` mémorisent le crédit "vivant" du
  membre : un membre ne rapporte qu'UN point à la fois, quel que soit le
  nombre de départs/retours (voir InviteLink).

Tous les IDs Discord (snowflakes) sont en BigInteger.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from utils.db.base import Base, TimestampMixin

# Valeurs par défaut de la config (reprises de la V3).
DEFAULT_REWARD_THRESHOLD = 10

# Message par défaut de l'annonce "qui a invité qui" (Paul, 2026-09-28).
# {inviter}/{inviter_mention} retombent sur un texte neutre quand
# inviter_id est None (vanity/externe/ambigu — voir cogs/events/invite_listener.py).
DEFAULT_ANNOUNCE_MESSAGE = (
    "{mention} a été invité par {inviter} sur le serveur, "
    "nous sommes maintenant **{member_count}**."
)


class InviteConfig(Base, TimestampMixin):
    """Configuration du système d'invitations pour un serveur."""

    __tablename__ = "invite_configs"

    # guild_id en PK : une seule config par serveur.
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Rôle attribué automatiquement quand un membre atteint le seuil d'invites.
    reward_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reward_threshold: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_REWARD_THRESHOLD, nullable=False
    )

    announce_active: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )
    announce_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    announce_message: Mapped[str] = mapped_column(
        Text, default=DEFAULT_ANNOUNCE_MESSAGE,
        server_default=DEFAULT_ANNOUNCE_MESSAGE, nullable=False,
    )

    def to_dict(self) -> dict:
        """Représentation dict de la config (clés stables pour la View/manager)."""
        return {
            "enabled": self.enabled,
            "reward_role_id": self.reward_role_id,
            "reward_threshold": self.reward_threshold,
            "announce_active": self.announce_active,
            "announce_channel_id": self.announce_channel_id,
            "announce_message": self.announce_message,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<InviteConfig guild_id={self.guild_id} enabled={self.enabled} "
            f"reward_role_id={self.reward_role_id} threshold={self.reward_threshold}>"
        )


class InviteStat(Base, TimestampMixin):
    """Compteurs d'invitations d'un membre sur un serveur."""

    __tablename__ = "invite_stats"

    # PK composite (guild_id, user_id) : une ligne par membre et par serveur.
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    regular: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    fake: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bonus: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    left: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        # Classement : tri des membres d'un serveur. L'index sur guild_id
        # accélère le SELECT ... WHERE guild_id = ?.
        Index("ix_invite_stats_guild", "guild_id"),
    )

    @property
    def total(self) -> int:
        """Total effectif : regular + bonus - left (jamais stocké).

        2026-12-01 (audit invitations, n°3) : `fake` n'est PLUS soustrait.
        Une arrivée de compte récent n'incrémente jamais `regular` (voir
        invite_manager.record_join) : la soustraire en plus revenait à
        retirer un point à l'inviteur pour chaque vrai nouvel utilisateur
        de Discord. `fake` reste affiché à titre informatif. Calculé à la
        volée, donc tous les totaux existants sont corrigés sans migration.
        """
        return self.regular + self.bonus - self.left

    def to_dict(self) -> dict:
        """Représentation dict compatible avec le format V3 (total inclus)."""
        return {
            "regular": self.regular,
            "fake": self.fake,
            "bonus": self.bonus,
            "left": self.left,
            "total": self.total,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<InviteStat guild_id={self.guild_id} user_id={self.user_id} "
            f"total={self.total} (reg={self.regular} bonus={self.bonus} "
            f"fake={self.fake} left={self.left})>"
        )


class InviteLink(Base, TimestampMixin):
    """Lien d'invitation : quel membre a été invité par qui."""

    __tablename__ = "invite_links"

    # PK composite (guild_id, member_id) : un membre n'a qu'un inviteur "actif"
    # par serveur (la dernière arrivée écrase la précédente en cas de re-join).
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    member_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    # Inviteur (nullable : arrivée via vanity, lien sans inviteur, ou indéterminée).
    inviter_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    invite_code: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # Le compte du membre était-il "fake" (récent) à l'arrivée ?
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # La pénalité "left" a-t-elle déjà été appliquée pour ce membre ?
    # Garantit l'idempotence : un départ ne pénalise l'inviteur qu'une fois.
    counted_left: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Crédit "vivant" du membre (2026-12-01, audit invitations n°1 et n°4).
    # Un membre ne rapporte qu'UN point à la fois : tant que ce champ est
    # renseigné, un nouveau retour sur le serveur (même via un autre lien)
    # ne recrédite personne. Il n'est remis à None que si le crédit est
    # annulé par la pénalité "left" (départ < 24h après `credited_at`) ou
    # par une réinitialisation complète du classement du serveur.
    credited_inviter_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Date du crédit : c'est elle (et non plus updated_at, qui n'est pas
    # rafraîchi quand un retour ne modifie aucune valeur) qui sert à la
    # fenêtre de pénalité "left".
    credited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # Retrouver rapidement tous les membres invités par un inviteur donné.
        Index("ix_invite_links_inviter", "guild_id", "inviter_id"),
    )

    def to_dict(self) -> dict:
        return {
            "guild_id": self.guild_id,
            "member_id": self.member_id,
            "inviter_id": self.inviter_id,
            "invite_code": self.invite_code,
            "is_fake": self.is_fake,
            "counted_left": self.counted_left,
            "credited_inviter_id": self.credited_inviter_id,
            "credited_at": self.credited_at,
            "created_at": self.created_at,
            # updated_at : date de la dernière modification de la ligne. N'est
            # PLUS utilisé pour la fenêtre de pénalité "left" (2026-12-01) :
            # SQLAlchemy n'émet aucun UPDATE quand un retour ne change aucune
            # valeur, donc updated_at n'était pas fiable — voir credited_at.
            "updated_at": self.updated_at,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<InviteLink guild_id={self.guild_id} member_id={self.member_id} "
            f"inviter_id={self.inviter_id} code={self.invite_code!r} "
            f"is_fake={self.is_fake} counted_left={self.counted_left}>"
        )