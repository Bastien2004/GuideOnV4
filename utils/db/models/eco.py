"""
utils/db/models/eco.py — Modèles du système d'économie (/eco).

Trois tables, toutes scopées par guild_id : chaque joueur a un solde
DIFFÉRENT sur chaque serveur, aucun partage inter-serveurs (cf. demande
de Paul : 80$ sur le serveur A et 98821$ sur le serveur B ne permettent
pas d'acheter un objet à 98880 sur le serveur C).

- EcoConfig : 1 ligne par serveur (PK = guild_id). Config du système :
  montant du /eco daily (200$ par défaut), activation du leaderboard,
  monnaie du serveur (nom + symbole/emoji) et salon des logs économie.
  Équivalent de InviteConfig / ExpConfig.

- EcoAccount : 1 ligne par (serveur, membre). Solde courant (balance) et
  horodatage de la dernière réclamation /eco daily (last_daily_at), pour
  le cooldown GLISSANT de 24h (last_daily_at + 24h <= now, pas un reset
  à heure fixe). Le solde ne descend jamais sous 0 — clampé côté manager
  (utils.managers.eco_manager), pas de notion de dette en V1.
  Quand un membre quitte le serveur, son solde est remis à 0 mais la
  ligne est CONSERVÉE (last_daily_at compris) : sinon quitter/revenir
  permettrait de réclamer un nouveau daily immédiatement.

- EcoTransactionLog : historique append-only de tout mouvement de solde
  (gain /eco daily, ajustement admin via /eco gestion). Répond à "qui a
  donné/retiré combien, à qui, quand, pourquoi" sans reconstruction —
  balance_after fige le solde résultant au moment du mouvement. Pensée
  pour un futur /eco historique, et pour couvrir dès le départ les
  mouvements à venir (achats boutique, transferts entre joueurs) sans
  avoir à redesigner la table : il suffira d'ajouter des valeurs à
  EcoTransactionType.

Tous les IDs Discord (snowflakes) sont en BigInteger — convention des
modèles récents (invite.py, exp.py), à préférer au String(32) legacy
utilisé par boutique.py/permission.py (code V3 compat, pas pertinent ici).
"""
from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Enum, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from utils.db.base import Base, TimestampMixin

# Valeurs par défaut de la config.
DEFAULT_DAILY_AMOUNT = 200
DEFAULT_LEADERBOARD_ENABLED = True
DEFAULT_CURRENCY_NAME = "Dollars"
DEFAULT_CURRENCY_SYMBOL = "$"
DEFAULT_PAY_ENABLED = True


class EcoTransactionType(str, enum.Enum):
    """Type de mouvement enregistré dans EcoTransactionLog.

    Prévu pour grandir (ex: SHOP_PURCHASE, TRANSFER) SANS migration :
    native_enum=False stocke la valeur en texte (VARCHAR(16)) et
    SQLAlchemy ne crée pas de contrainte CHECK, donc ajouter une valeur
    ici suffit. Seule contrainte : 16 caractères maximum par valeur.
    """

    DAILY = "daily"
    ADMIN_ADD = "admin_add"
    ADMIN_REMOVE = "admin_remove"
    MEMBER_LEFT = "member_left"  # départ du serveur : solde remis à 0
    TRANSFER_OUT = "transfer_out"  # /eco pay : don envoyé (amount < 0)
    TRANSFER_IN = "transfer_in"    # /eco pay : don reçu (amount > 0)
    SHOP_PURCHASE = "shop_purchase"  # /eco shop : achat (amount < 0)
    SHOP_REFUND = "shop_refund"      # /eco shop : remboursement (rôle impossible à donner)
    DROP = "drop"                    # /eco drop : argent récupéré dans un drop (2026-12)
    # Gains par message / minute en vocal : PAS une ligne par message (la
    # table grossirait trop) ; totaux par jour dans EcoActivityTotal.


class EcoConfig(Base, TimestampMixin):
    """Configuration du système d'économie pour un serveur."""

    __tablename__ = "eco_configs"

    # guild_id en PK : une seule config par serveur.
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    daily_amount: Mapped[int] = mapped_column(
        Integer,
        default=DEFAULT_DAILY_AMOUNT,
        nullable=False,
        server_default=str(DEFAULT_DAILY_AMOUNT),
    )

    # Désactivable par serveur (Paul : "peut être désactivé par les admin
    # depuis le /eco config selon les serveurs").
    leaderboard_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=DEFAULT_LEADERBOARD_ENABLED,
        nullable=False,
        server_default="true",
    )

    # Monnaie du serveur : nom affiché dans les textes ("GuideCoins") et
    # symbole collé aux montants ("1 250 🪙"). Le symbole peut être un
    # emoji Unicode, un emoji personnalisé "<:nom:id>" ou un court texte.
    currency_name: Mapped[str] = mapped_column(
        String(32), default=DEFAULT_CURRENCY_NAME, nullable=False,
        server_default=DEFAULT_CURRENCY_NAME,
    )
    currency_symbol: Mapped[str] = mapped_column(
        String(64), default=DEFAULT_CURRENCY_SYMBOL, nullable=False,
        server_default=DEFAULT_CURRENCY_SYMBOL,
    )

    # Salon des logs économie (ajouts/retraits admin, départs, dons, config).
    # None = pas de logs.
    log_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # /eco pay (dons entre membres) : désactivable par les admins.
    pay_enabled: Mapped[bool] = mapped_column(
        Boolean, default=DEFAULT_PAY_ENABLED, nullable=False, server_default="true",
    )

    # Gains par activité (2026-12) : montant par message (même délai
    # anti-spam de 60 s que l'EXP) et par minute en vocal, mêmes salons /
    # rôles exclus que l'EXP (cf. cogs/events/exp_listener.py). 0 = désactivé.
    money_per_message: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    money_per_voice_minute: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")

    # Personnalisation du catalogue /eco shop (/eco config_shop). None =
    # texte / couleur GuideOn. L'image n'est affichée que si le serveur est
    # Gold+ (gardée en base si l'abonnement s'arrête, comme la bienvenue).
    shop_title: Mapped[str | None] = mapped_column(String(100), nullable=True)
    shop_description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    shop_color: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_image_url: Mapped[str | None] = mapped_column(String(512), nullable=True)

    def to_dict(self) -> dict:
        """Représentation dict de la config (clés stables pour la view/manager)."""
        return {
            "daily_amount": self.daily_amount,
            "leaderboard_enabled": self.leaderboard_enabled,
            "currency_name": self.currency_name,
            "currency_symbol": self.currency_symbol,
            "log_channel_id": self.log_channel_id,
            "pay_enabled": self.pay_enabled,
            "money_per_message": self.money_per_message or 0,
            "money_per_voice_minute": self.money_per_voice_minute or 0,
            "shop_title": self.shop_title,
            "shop_description": self.shop_description,
            "shop_color": self.shop_color,
            "shop_image_url": self.shop_image_url,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<EcoConfig guild_id={self.guild_id} daily_amount={self.daily_amount} "
            f"leaderboard_enabled={self.leaderboard_enabled}>"
        )


class EcoAccount(Base, TimestampMixin):
    """Solde d'un membre sur un serveur donné."""

    __tablename__ = "eco_accounts"

    # PK composite (guild_id, user_id) : une ligne par membre et par
    # serveur — c'est CE découplage qui garantit l'isolation des soldes
    # entre serveurs (aucune colonne "solde global" nulle part).
    guild_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    balance: Mapped[int] = mapped_column(
        BigInteger, default=0, nullable=False, server_default="0"
    )

    # Dernière réclamation /eco daily réussie. None = jamais réclamé
    # (autorisé immédiatement). Cooldown glissant : comparé à
    # now - timedelta(hours=24) côté manager, PAS un reset à heure fixe.
    last_daily_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        # Classement : lister/trier les membres d'un serveur.
        Index("ix_eco_accounts_guild", "guild_id"),
        # Classement trié directement en base (ORDER BY balance DESC LIMIT n).
        Index("ix_eco_accounts_guild_balance", "guild_id", "balance"),
    )

    def to_dict(self) -> dict:
        return {
            "guild_id": self.guild_id,
            "user_id": self.user_id,
            "balance": self.balance,
            "last_daily_at": self.last_daily_at,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<EcoAccount guild_id={self.guild_id} user_id={self.user_id} "
            f"balance={self.balance} last_daily_at={self.last_daily_at}>"
        )


class EcoTransactionLog(Base, TimestampMixin):
    """Historique append-only des mouvements de solde.

    Jamais modifiée/supprimée en usage normal — seulement des INSERT.
    created_at (TimestampMixin) sert d'horodatage du mouvement.
    """

    __tablename__ = "eco_transaction_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)  # compte concerné

    type: Mapped[EcoTransactionType] = mapped_column(
        Enum(EcoTransactionType, name="eco_transaction_type", native_enum=False, length=16),
        nullable=False,
    )

    # Delta RÉELLEMENT appliqué au solde (peut être négatif pour un
    # retrait). Si un /eco gestion retirer demande plus que le solde
    # disponible, amount = -balance_avant (clampé), PAS la valeur
    # demandée par l'admin — balance_after reste donc toujours cohérent
    # avec balance_avant + amount.
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # Solde après application du mouvement (snapshot, pas de recalcul
    # nécessaire pour afficher l'historique).
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # Auteur de l'action : None pour /eco daily (le joueur agit sur son
    # propre compte, cf. user_id). Sinon l'admin qui a exécuté /eco
    # gestion — toujours renseigné pour ce type de mouvement.
    actor_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Autre membre concerné par un don (/eco pay) : le receveur sur la ligne
    # TRANSFER_OUT, l'envoyeur sur la ligne TRANSFER_IN. None sinon.
    counterparty_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        # Historique d'un membre sur un serveur donné (/eco historique à venir).
        Index("ix_eco_tx_guild_user", "guild_id", "user_id"),
        # Audit chronologique à l'échelle du serveur.
        Index("ix_eco_tx_guild_created", "guild_id", "created_at"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "guild_id": self.guild_id,
            "user_id": self.user_id,
            "type": self.type.value,
            "amount": self.amount,
            "balance_after": self.balance_after,
            "actor_id": self.actor_id,
            "reason": self.reason,
            "counterparty_id": self.counterparty_id,
            "created_at": self.created_at,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return (
            f"<EcoTransactionLog id={self.id} guild_id={self.guild_id} "
            f"user_id={self.user_id} type={self.type.value} amount={self.amount} "
            f"balance_after={self.balance_after}>"
        )


class EcoActivityTotal(Base, TimestampMixin):
    """Argent gagné par activité (messages / vocal), total par serveur et par jour (UTC).

    Une ligne par (serveur, jour) mise à jour à chaque gain : sert au
    « distribué aujourd'hui » de /eco top sans écrire une ligne
    d'historique par message.
    """

    __tablename__ = "eco_activity_totals"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    message_amount: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False, server_default="0")
    voice_amount: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False, server_default="0")


class EcoDrop(Base, TimestampMixin):
    """Drop lancé par /eco drop : un message avec un bouton « Récupérer »."""

    __tablename__ = "eco_drops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # "money" / "item" / "invites" / "exp"
    reward_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # argent, invitations, EXP
    item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    item_name: Mapped[str | None] = mapped_column(String(50), nullable=True)   # copie à la création
    item_emoji: Mapped[str | None] = mapped_column(String(64), nullable=True)

    winners_max: Mapped[int] = mapped_column(Integer, default=1, nullable=False, server_default="1")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Fin : tous les gains récupérés ("claimed"), délai dépassé ("expired"), article supprimé…
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)

    __table_args__ = (
        Index("ix_eco_drops_open", "ended_at", "expires_at"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id, "guild_id": self.guild_id, "channel_id": self.channel_id,
            "message_id": self.message_id, "created_by": self.created_by,
            "reward_type": self.reward_type, "amount": self.amount, "item_id": self.item_id,
            "item_name": self.item_name, "item_emoji": self.item_emoji,
            "winners_max": self.winners_max, "expires_at": self.expires_at,
            "ended_at": self.ended_at, "end_reason": self.end_reason, "created_at": self.created_at,
        }


class EcoDropClaim(Base, TimestampMixin):
    """Un membre qui a récupéré un drop (unique par drop et par membre)."""

    __tablename__ = "eco_drop_claims"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    drop_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (
        UniqueConstraint("drop_id", "user_id", name="uq_eco_drop_claim"),
        Index("ix_eco_drop_claims_drop", "drop_id"),
    )
