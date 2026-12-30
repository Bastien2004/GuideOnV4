"""
utils/db/models/boutique.py — Modèle boutique (VIP + Gold+ + Avatar Perso).

Table unique `shop_entries` pour les différents types d'abonnement/add-on :
- VIP           : rattaché à un utilisateur Discord (discord_id = user_id)
- Gold+         : rattaché à un serveur Discord (discord_id = guild_id)
- Avatar Perso  : rattaché à un serveur Discord (discord_id = guild_id)

On stocke discord_id en String : les IDs Discord sont des snowflakes 64 bits
qui dépassent l'INT signé de PostgreSQL et qu'on manipule en str partout
ailleurs dans le bot (compat V3). Une seule table = un seul endroit à migrer,
un seul refresh de cache, un seul endpoint d'écriture.

2026-10-06 (Paul) : ajout de ShopRole.AVATAR_PERSO — nouvel add-on boutique
indépendant de Gold+ (pas de lien entre les deux), pour l'offre "avatar de
bot personnalisé par serveur". Comme pour Gold+, l'achat se fait hors bot
(Paul applique manuellement via /dev avatar_bot après paiement) — cette
entrée ne sert qu'à garder une trace de "qui a payé cet add-on", pas à
déclencher quoi que ce soit automatiquement.
"""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from utils.db.base import Base, TimestampMixin


class ShopRole(str, enum.Enum):
    """Type d'entrée boutique. La valeur str matche les clés JSON V3."""

    VIP = "VIP"
    GOLD_PLUS = "Gold+"
    AVATAR_PERSO = "Avatar Perso"


class ShopEntry(Base, TimestampMixin):
    """
    Une entrée = (role, discord_id).

    Exemples :
        ShopEntry(role=ShopRole.VIP,           discord_id="930821995787091988")
        ShopEntry(role=ShopRole.GOLD_PLUS,      discord_id="1411296579528294402")
        ShopEntry(role=ShopRole.AVATAR_PERSO,   discord_id="1411296579528294402")
    """

    __tablename__ = "shop_entries"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    role: Mapped[ShopRole] = mapped_column(
        Enum(ShopRole, name="shop_role", native_enum=False, length=16),
        nullable=False,
        index=True,
    )

    # snowflake Discord (user_id pour VIP, guild_id pour Gold+)
    discord_id: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (
        # On ne veut pas deux fois le même couple (role, discord_id)
        UniqueConstraint("role", "discord_id", name="uq_shop_role_discord_id"),
        # Lookup principal du refresh cache : "tous les discord_id d'un role"
        Index("ix_shop_role_discord", "role", "discord_id"),
    )

    def __repr__(self) -> str:
        return f"<ShopEntry role={self.role.value!r} discord_id={self.discord_id!r}>"


class ShopSubscription(Base, TimestampMixin):
    """
    Une RAISON d'avoir un accès (2026-12, mise à jour boutique).

    `shop_entries` répond à « qui a accès ? » ; cette table répond à
    « pourquoi, grâce à qui, et jusqu'à quand ? ». Un même serveur peut avoir
    plusieurs raisons en même temps (deux abonnements payés par deux personnes,
    un cadeau de l'équipe…) : l'accès reste tant qu'il en reste UNE active.
    """

    __tablename__ = "shop_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    role: Mapped[ShopRole] = mapped_column(
        Enum(ShopRole, name="shop_role", native_enum=False, length=16), nullable=False,
    )
    # Bénéficiaire : user_id pour VIP, guild_id pour Gold+ / Avatar Perso.
    discord_id: Mapped[str] = mapped_column(String(32), nullable=False)

    # "site" (payé), "manuel" (équipe), "vip" (Gold+ inclus dans un VIP),
    # "historique" (accès d'avant cette mise à jour, origine inconnue).
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    # Identifiant unique de l'abonnement (ID PayPal côté site). Plusieurs NULL autorisés.
    reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Utilisateur Discord qui paie (ou qui offre, pour un emplacement VIP).
    payer_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # NULL = sans date de fin connue (se termine sur ordre du site ou de l'équipe).
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Renouvellement arrêté : l'accès va jusqu'à expires_at, sans délai de grâce.
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    granted_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)

    __table_args__ = (
        UniqueConstraint("reference", name="uq_shop_subscription_reference"),
        Index("ix_shop_subscription_target", "role", "discord_id"),
        Index("ix_shop_subscription_open", "ended_at", "expires_at"),
        Index("ix_shop_subscription_payer", "payer_id"),
    )


class ShopEvent(Base, TimestampMixin):
    """Journal de la boutique : une ligne par changement, jamais modifiée."""

    __tablename__ = "shop_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    discord_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payer_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actor_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detail: Mapped[str | None] = mapped_column(String(200), nullable=True)

    __table_args__ = (
        Index("ix_shop_event_target", "discord_id", "id"),
    )
