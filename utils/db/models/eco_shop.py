"""
utils/db/models/eco_shop.py — Boutique du système d'économie (/eco shop).

Deux tables, scopées par guild_id (une boutique différente par serveur) :

- EcoShopItem : un article créé par les admins (/eco articles). Quatre
  types (EcoShopItemType) :
    * role       : rôle donné à l'achat, gardé ;
    * temp_role  : rôle donné pour `duration_seconds`, retiré à la fin
                   (boucle cogs/events/eco_shop_listener.py) ;
    * item       : objet rangé dans /eco inventaire. `usable` = True →
                   bouton « Utiliser » qui prévient le staff (salon des
                   logs économie) ; sinon simple objet de collection ;
    * boost      : multiplie par `multiplier`, pendant `duration_seconds`,
                   ce que vise `boost_target` : "daily" (montant du
                   /eco daily) ou "exp" (gains d'EXP messages + vocal).
                   D'autres cibles pourront s'ajouter sans migration.
  Options : emoji, description, stock (None = illimité, sinon exemplaires
  RESTANTS), limite d'achats par membre, rôle requis, visible/masqué.

- EcoPurchase : un achat (une ligne par exemplaire acheté). Sert à la fois
  d'inventaire, de suivi des rôles temporaires et boosts actifs, et de
  compteur pour la limite par membre. Le nom/emoji/type/rôle de l'article
  sont COPIÉS à l'achat : supprimer ou modifier un article ne casse pas
  les inventaires ni l'expiration des rôles temporaires déjà vendus.
  ended_at : objet utilisé, rôle temporaire retiré, ou inventaire perdu
  (départ du serveur). Une ligne avec ended_at = None est « active ».

Le débit et le remboursement passent par EcoTransactionLog (types
SHOP_PURCHASE / SHOP_REFUND, cf. utils/db/models/eco.py).
"""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from utils.db.base import Base, TimestampMixin


class EcoShopItemType(str, enum.Enum):
    ROLE = "role"
    TEMP_ROLE = "temp_role"
    ITEM = "item"
    BOOST = "boost"


class EcoShopItem(Base, TimestampMixin):
    """Article de la boutique d'un serveur."""

    __tablename__ = "eco_shop_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    name: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str | None] = mapped_column(String(200), nullable=True)
    emoji: Mapped[str | None] = mapped_column(String(64), nullable=True)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)

    type: Mapped[EcoShopItemType] = mapped_column(
        Enum(EcoShopItemType, name="eco_shop_item_type", native_enum=False, length=16),
        nullable=False,
    )

    # role / temp_role : rôle donné. None tant que l'admin ne l'a pas choisi
    # (l'article ne peut pas être rendu visible sans).
    role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # temp_role / boost : durée de l'effet.
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # boost : multiplicateur (2 à 5) et cible ("daily" / "exp").
    multiplier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    boost_target: Mapped[str] = mapped_column(String(16), default="daily", nullable=False, server_default="daily")
    # item : True = « Utiliser » prévient le staff ; False = objet de collection.
    usable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")

    # Exemplaires restants (None = illimité).
    stock: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Achats maximum par membre (None = illimité).
    per_member_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Rôle nécessaire pour acheter (None = tout le monde).
    required_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Visible dans /eco shop. Un nouvel article est masqué jusqu'à ce que
    # l'admin le publie (il peut d'abord régler rôle, stock, etc.).
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")

    __table_args__ = (Index("ix_eco_shop_items_guild", "guild_id"),)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "guild_id": self.guild_id,
            "name": self.name,
            "description": self.description,
            "emoji": self.emoji,
            "price": self.price,
            "type": self.type.value,
            "role_id": self.role_id,
            "duration_seconds": self.duration_seconds,
            "multiplier": self.multiplier,
            "boost_target": self.boost_target,
            "usable": self.usable,
            "stock": self.stock,
            "per_member_limit": self.per_member_limit,
            "required_role_id": self.required_role_id,
            "enabled": self.enabled,
        }


class EcoPurchase(Base, TimestampMixin):
    """Un exemplaire acheté (inventaire / rôle temporaire / boost)."""

    __tablename__ = "eco_purchases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # Article d'origine (peut ne plus exister : pas de clé étrangère).
    item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Copie de l'article au moment de l'achat.
    item_type: Mapped[EcoShopItemType] = mapped_column(
        Enum(EcoShopItemType, name="eco_shop_item_type", native_enum=False, length=16),
        nullable=False,
    )
    item_name: Mapped[str] = mapped_column(String(50), nullable=False)
    item_emoji: Mapped[str | None] = mapped_column(String(64), nullable=True)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    multiplier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    boost_target: Mapped[str] = mapped_column(String(16), default="daily", nullable=False, server_default="daily")
    usable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")

    # temp_role / boost : fin de l'effet.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Fin de vie : objet utilisé, rôle temporaire retiré, départ du serveur.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # "used" / "expired" / "left" / "refunded" / "admin_removed" / "admin_reset"
    # (None tant que l'achat est actif).
    end_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Origine : "shop" (achat), "admin" (/eco inv_admin, gratuit), "drop" (/eco drop, gratuit).
    source: Mapped[str] = mapped_column(String(16), default="shop", nullable=False, server_default="shop")

    __table_args__ = (
        Index("ix_eco_purchases_guild_user", "guild_id", "user_id"),
        Index("ix_eco_purchases_item_user", "item_id", "user_id"),
        # Boucle d'expiration des rôles temporaires.
        Index("ix_eco_purchases_expiry", "ended_at", "expires_at"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "guild_id": self.guild_id,
            "user_id": self.user_id,
            "item_id": self.item_id,
            "item_type": self.item_type.value,
            "item_name": self.item_name,
            "item_emoji": self.item_emoji,
            "price": self.price,
            "role_id": self.role_id,
            "multiplier": self.multiplier,
            "boost_target": self.boost_target,
            "usable": self.usable,
            "expires_at": self.expires_at,
            "ended_at": self.ended_at,
            "end_reason": self.end_reason,
            "source": self.source or "shop",
            "created_at": self.created_at,
        }
