"""
utils/managers/eco_shop_manager.py — Boutique du système d'économie.

Articles (création / modification par les admins), achats, inventaire,
rôles temporaires et boosts. Les modèles sont décrits dans
utils/db/models/eco_shop.py.

Achat atomique : l'article (stock) ET le compte de l'acheteur sont
verrouillés en base (SELECT ... FOR UPDATE) pendant toute la transaction,
comme pour /eco pay (cf. utils/managers/eco_manager.py). Le stock ne peut
donc jamais passer sous 0 et le solde jamais sous 0, même avec des achats
simultanés. Ordre de verrouillage : article puis compte, partout.

La partie Discord (donner le rôle) est faite APRÈS l'achat par la vue ;
si elle échoue, la vue appelle refund_purchase() qui rend l'argent et
l'exemplaire.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

import discord
from sqlalchemy import func, or_, select

from utils.db.models.eco import EcoTransactionType
from utils.db.models.eco_shop import EcoPurchase, EcoShopItem, EcoShopItemType
from utils.db.session import get_session
from utils.managers.eco_manager import (
    EcoError,
    _get_lock,
    _locked_account,
    _log_transaction,
    _as_aware_utc,
    normalize_currency_symbol,
)

# ============================================================
# 🔩 Limites
# ============================================================

MAX_ITEMS_STANDARD = 15
MAX_ITEMS_GOLD = 25  # = maximum d'options d'un menu déroulant Discord

NAME_MAX = 50
DESCRIPTION_MAX = 200
MAX_PRICE = 1_000_000_000
MAX_STOCK = 100_000
MAX_PER_MEMBER = 1_000
MIN_DURATION = timedelta(minutes=1)
MAX_DURATION = timedelta(days=365)
MULTIPLIERS = (2, 3, 4, 5)

TYPE_LABELS = {
    "role": ("Rôle", "🎭"),
    "temp_role": ("Rôle temporaire", "⏳"),
    "item": ("Objet", "📦"),
    "boost": ("Boost", "🚀"),
}

# Cibles d'un boost : clé → (libellé, emoji, explication). Ajouter une cible
# ici (+ l'appliquer là où le gain est calculé) suffit, sans migration.
BOOST_TARGETS = {
    "daily": ("Daily", "🎁", "montant du /eco daily"),
    "exp": ("EXP", "✨", "gains d'EXP (messages et vocal)"),
}


class ShopError(EcoError):
    """Erreur boutique, message prêt à afficher."""


def max_items(guild_id: int) -> int:
    from utils.managers.boutique_manager import is_gold_id
    try:
        return MAX_ITEMS_GOLD if is_gold_id(guild_id) else MAX_ITEMS_STANDARD
    except Exception:
        return MAX_ITEMS_STANDARD


def items_limit_message(guild_id: int) -> str:
    limit = max_items(guild_id)
    if limit >= MAX_ITEMS_GOLD:
        return f"La boutique est pleine (**{limit} articles** maximum)."
    return (
        f"La boutique est pleine (**{limit} articles** maximum).\n"
        f"-# ➥ Passe en **Gold+** pour aller jusqu'à {MAX_ITEMS_GOLD} articles."
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ============================================================
# ✅ Validation des champs
# ============================================================

def normalize_name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if not name:
        raise ShopError("Le **nom** de l'article ne peut pas être vide.")
    if len(name) > NAME_MAX:
        raise ShopError(f"Le **nom** fait {NAME_MAX} caractères maximum.")
    return name


def normalize_description(raw: Optional[str]) -> Optional[str]:
    text = " ".join((raw or "").split())
    if len(text) > DESCRIPTION_MAX:
        raise ShopError(f"La **description** fait {DESCRIPTION_MAX} caractères maximum.")
    return text or None


def normalize_emoji(raw: Optional[str], *, guild_emojis: Iterable = (), get_emoji=None) -> Optional[str]:
    """Emoji d'un article : emoji Unicode, emoji du serveur (nom ou <:nom:id>), ou rien."""
    s = (raw or "").strip()
    if not s:
        return None
    from views.reaction_role.config_view import _is_single_unicode_emoji
    if _is_single_unicode_emoji(s) and ord(s[0]) >= 0x2190:  # exclut €, £, ¥… (symboles, pas des emojis)
        return s
    try:
        value = normalize_currency_symbol(s, guild_emojis=guild_emojis, get_emoji=get_emoji)
    except EcoError:
        value = None
    if value and value.startswith("<"):
        return value
    raise ShopError("L'**emoji** doit être un emoji (ex : 🎨) ou le nom d'un emoji du serveur.")


def select_emoji(value: Optional[str]):
    """Emoji utilisable dans un menu déroulant (sinon None, pour éviter un 400 « Invalid emoji »)."""
    if not value:
        return None
    if value.startswith("<"):
        return discord.PartialEmoji.from_str(value)
    if ord(value[0]) >= 0x1F000:
        return value
    return None


def parse_int(raw: str, *, label: str, minimum: int, maximum: int, allow_empty: bool = False) -> Optional[int]:
    """Entier saisi par un humain ('1 500'). Vide → None si allow_empty."""
    cleaned = re.sub(r"[\s  _]+", "", raw or "")
    if not cleaned:
        if allow_empty:
            return None
        raise ShopError(f"Le champ **{label}** est obligatoire.")
    if not cleaned.isdigit():
        raise ShopError(f"**{label}** : nombre entier attendu.")
    n = int(cleaned)
    if not minimum <= n <= maximum:
        raise ShopError(f"**{label}** : entre {minimum:,} et {maximum:,}.".replace(",", " "))
    return n


def parse_item_duration(raw: str) -> int:
    """Durée d'un rôle temporaire / boost : '7d', '12h', '1d12h'. Renvoie des secondes."""
    from utils.datetime_utils import parse_duration
    try:
        td = parse_duration((raw or "").strip())
    except ValueError:
        raise ShopError("**Durée** invalide. Exemples : `30m`, `12h`, `7d`, `1d12h`.")
    if td < MIN_DURATION or td > MAX_DURATION:
        raise ShopError("La **durée** doit être comprise entre 1 minute et 365 jours.")
    return int(td.total_seconds())


def format_item_duration(seconds: Optional[int]) -> str:
    from utils.datetime_utils import format_duration
    return format_duration(timedelta(seconds=seconds or 0))


def shop_role_problem(guild: discord.Guild, role: Optional[discord.Role]) -> Optional[str]:
    """Raison pour laquelle ce rôle ne peut pas être vendu (None si OK)."""
    from utils.invite_rewards import dangerous_permissions
    if role is None:
        return "Rôle **introuvable**."
    if role.is_default():
        return "Le rôle **everyone** ne peut pas être vendu."
    if role.managed:
        return "Ce rôle est **géré** par une intégration et ne peut pas être attribué."
    me = guild.me
    if me is not None and role >= me.top_role:
        return (
            f"Je ne peux pas attribuer {role.mention} : son rang est **supérieur ou égal** au mien.\n"
            "-# Placez mon rôle plus haut dans la hiérarchie."
        )
    if me is not None and not me.guild_permissions.manage_roles:
        return "Il me manque la permission **Gérer les rôles**."
    dangerous = dangerous_permissions(role)
    if dangerous:
        return (
            f"{role.mention} donne des permissions sensibles ({', '.join(dangerous)}).\n"
            "-# Un rôle vendu en boutique ne doit pas donner de pouvoir de modération ou d'administration."
        )
    return None


def item_problem(item: dict) -> Optional[str]:
    """Ce qui manque pour publier l'article (None si complet)."""
    if item["type"] in ("role", "temp_role") and not item.get("role_id"):
        return "Choisis le **rôle** donné par cet article."
    if item["type"] in ("temp_role", "boost") and not item.get("duration_seconds"):
        return "Choisis la **durée** de l'article."
    if item["type"] == "boost" and item.get("multiplier") not in MULTIPLIERS:
        return "Choisis le **multiplicateur** du boost."
    if item["type"] == "boost" and item.get("boost_target") not in BOOST_TARGETS:
        return "Choisis ce que **booste** l'article (daily ou EXP)."
    return None


# ============================================================
# 🛒 Articles (admin)
# ============================================================

async def list_items(guild_id: int, *, enabled_only: bool = False) -> list[dict]:
    """Articles du serveur. Boutique : visibles uniquement, du moins cher au plus cher."""
    stmt = select(EcoShopItem).where(EcoShopItem.guild_id == guild_id)
    if enabled_only:
        stmt = stmt.where(EcoShopItem.enabled.is_(True)).order_by(EcoShopItem.price.asc(), EcoShopItem.id.asc())
    else:
        stmt = stmt.order_by(EcoShopItem.id.asc())
    async with get_session() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [r.to_dict() for r in rows]


async def get_item(guild_id: int, item_id: int) -> Optional[dict]:
    async with get_session() as session:
        row = await session.get(EcoShopItem, item_id)
        if row is None or row.guild_id != guild_id:
            return None
        return row.to_dict()


async def _name_taken(session, guild_id: int, name: str, exclude_id: Optional[int] = None) -> bool:
    stmt = select(EcoShopItem.id).where(
        EcoShopItem.guild_id == guild_id, func.lower(EcoShopItem.name) == name.lower()
    )
    if exclude_id is not None:
        stmt = stmt.where(EcoShopItem.id != exclude_id)
    return (await session.execute(stmt)).first() is not None


async def create_item(
    guild_id: int,
    *,
    type_: str,
    name: str,
    price: int,
    description: Optional[str] = None,
    emoji: Optional[str] = None,
    duration_seconds: Optional[int] = None,
    role_id: Optional[int] = None,
    boost_target: Optional[str] = None,
) -> dict:
    """Crée un article MASQUÉ (à publier une fois complet). Valeurs déjà validées."""
    item_type = EcoShopItemType(type_)
    async with _get_lock(guild_id):
        async with get_session() as session:
            count = (
                await session.execute(
                    select(func.count()).select_from(EcoShopItem).where(EcoShopItem.guild_id == guild_id)
                )
            ).scalar_one()
            if count >= max_items(guild_id):
                raise ShopError(items_limit_message(guild_id))
            if await _name_taken(session, guild_id, name):
                raise ShopError(f"Un article s'appelle déjà **{discord.utils.escape_markdown(name)}**.")
            row = EcoShopItem(
                guild_id=guild_id, type=item_type, name=name, price=price,
                description=description, emoji=emoji, duration_seconds=duration_seconds,
                multiplier=2 if item_type == EcoShopItemType.BOOST else None,
                boost_target=(boost_target or "daily") if item_type == EcoShopItemType.BOOST else "daily",
                role_id=role_id if item_type in (EcoShopItemType.ROLE, EcoShopItemType.TEMP_ROLE) else None,
                usable=item_type == EcoShopItemType.ITEM,
                enabled=False,
            )
            session.add(row)
            await session.flush()
            return row.to_dict()


_EDITABLE = {
    "name", "description", "emoji", "price", "role_id", "duration_seconds", "multiplier", "boost_target",
    "usable", "stock", "per_member_limit", "required_role_id", "enabled",
}


async def update_item(guild_id: int, item_id: int, **fields) -> dict:
    """Modifie un article (valeurs déjà validées). Republier exige un article complet."""
    clean = {k: v for k, v in fields.items() if k in _EDITABLE}
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await session.get(EcoShopItem, item_id, with_for_update=True)
            if row is None or row.guild_id != guild_id:
                raise ShopError("Cet article **n'existe plus**.")
            if "name" in clean and await _name_taken(session, guild_id, clean["name"], exclude_id=item_id):
                raise ShopError(f"Un article s'appelle déjà **{discord.utils.escape_markdown(clean['name'])}**.")
            for key, value in clean.items():
                setattr(row, key, value)
            data = row.to_dict()
            if data["enabled"]:
                problem = item_problem(data)
                if problem:
                    raise ShopError(problem)
            await session.flush()
            return row.to_dict()


async def delete_item(guild_id: int, item_id: int) -> Optional[dict]:
    """Supprime un article. Les exemplaires déjà achetés restent dans les inventaires."""
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await session.get(EcoShopItem, item_id)
            if row is None or row.guild_id != guild_id:
                return None
            data = row.to_dict()
            await session.delete(row)
    return data


# ============================================================
# 💳 Achat
# ============================================================

@dataclass
class PurchaseResult:
    purchase: dict
    item: dict
    old_balance: int
    new_balance: int


async def count_member_purchases(session, item_id: int, user_id: int) -> int:
    return (
        await session.execute(
            select(func.count()).select_from(EcoPurchase).where(
                EcoPurchase.item_id == item_id,
                EcoPurchase.user_id == user_id,
                or_(EcoPurchase.end_reason.is_(None), EcoPurchase.end_reason != "refunded"),
            )
        )
    ).scalar_one()


async def _active_boost(session, guild_id: int, user_id: int, now: datetime, target: str) -> Optional[EcoPurchase]:
    return (
        await session.execute(
            select(EcoPurchase).where(
                EcoPurchase.guild_id == guild_id,
                EcoPurchase.user_id == user_id,
                EcoPurchase.item_type == EcoShopItemType.BOOST,
                EcoPurchase.boost_target == target,
                EcoPurchase.ended_at.is_(None),
                EcoPurchase.expires_at > now,
            ).limit(1)
        )
    ).scalar_one_or_none()


async def _purchase_problem(session, item: dict, user_id: int, roles: set[int], now: datetime) -> Optional[str]:
    """Raison pour laquelle ce membre ne peut pas acheter l'article (None si OK, solde non compris)."""
    if not item["enabled"] or item_problem(item):
        return "Cet article n'est **plus disponible**."
    if item["required_role_id"] and item["required_role_id"] not in roles:
        return f"Il faut le rôle <@&{item['required_role_id']}> pour acheter cet article."
    if item["type"] in ("role", "temp_role") and item["role_id"] in roles:
        return f"Tu as **déjà** le rôle <@&{item['role_id']}>."
    if item["stock"] is not None and item["stock"] <= 0:
        return "Cet article est **épuisé**."
    if item["per_member_limit"] is not None:
        already = await count_member_purchases(session, item["id"], user_id)
        if already >= item["per_member_limit"]:
            return f"Tu as atteint la **limite** de {item['per_member_limit']} achat(s) pour cet article."
    if item["type"] == "boost":
        active = await _active_boost(session, item["guild_id"], user_id, now, item.get("boost_target") or "daily")
        if active is not None:
            ts = int(_as_aware_utc(active.expires_at).timestamp())
            label = BOOST_TARGETS.get(active.boost_target, (active.boost_target,))[0]
            return f"Tu as déjà un **boost {label}** actif (fin <t:{ts}:R>)."
    return None


async def check_purchase(guild_id: int, user_id: int, item: dict, *, member_role_ids: Iterable[int]) -> Optional[str]:
    """Pré-vérification (lecture seule) pour le récapitulatif : même règles que purchase()."""
    async with get_session() as session:
        return await _purchase_problem(session, item, user_id, set(member_role_ids), _utcnow())


async def purchase(guild_id: int, user_id: int, item_id: int, *, member_role_ids: Iterable[int],
                   expected_price: Optional[int] = None) -> PurchaseResult:
    """Achète un exemplaire de l'article (toutes les vérifications sont refaites ici).

    member_role_ids : rôles actuels du membre (rôle requis, rôle déjà possédé).
    expected_price  : prix affiché au membre dans le récapitulatif. Si un
                      admin a changé le prix entre-temps, l'achat est refusé
                      (le membre ne paie jamais un autre prix que celui affiché).
    """
    roles = set(member_role_ids)
    async with _get_lock(guild_id):
        async with get_session() as session:
            item = (
                await session.execute(
                    select(EcoShopItem).where(EcoShopItem.id == item_id).with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if item is None or item.guild_id != guild_id:
                raise ShopError("Cet article n'est **plus disponible**.")
            now = _utcnow()
            problem = await _purchase_problem(session, item.to_dict(), user_id, roles, now)
            if problem:
                raise ShopError(problem)
            if expected_price is not None and item.price != expected_price:
                raise ShopError("Le **prix** de cet article vient de changer : relance /eco shop pour voir le nouveau prix.")

            account = await _locked_account(session, guild_id, user_id, create=False)
            old_balance = account.balance if account is not None else 0
            if account is None or old_balance < item.price:
                raise ShopError("Ton **solde** est insuffisant pour cet achat.")

            account.balance = old_balance - item.price
            if item.stock is not None:
                item.stock -= 1

            expires_at = None
            if item.type in (EcoShopItemType.TEMP_ROLE, EcoShopItemType.BOOST):
                expires_at = now + timedelta(seconds=item.duration_seconds)
            row = EcoPurchase(
                guild_id=guild_id, user_id=user_id, item_id=item.id, item_type=item.type,
                item_name=item.name, item_emoji=item.emoji, price=item.price,
                role_id=item.role_id if item.type in (EcoShopItemType.ROLE, EcoShopItemType.TEMP_ROLE) else None,
                multiplier=item.multiplier if item.type == EcoShopItemType.BOOST else None,
                boost_target=item.boost_target if item.type == EcoShopItemType.BOOST else "daily",
                usable=bool(item.usable) if item.type == EcoShopItemType.ITEM else False,
                expires_at=expires_at,
            )
            session.add(row)
            _log_transaction(
                session, guild_id=guild_id, user_id=user_id, type_=EcoTransactionType.SHOP_PURCHASE,
                amount=-item.price, balance_after=account.balance, actor_id=user_id,
                reason=f"Achat : {item.name}",
            )
            await session.flush()
            result = PurchaseResult(row.to_dict(), item.to_dict(), old_balance, account.balance)
    forget_exp_boost(guild_id, user_id)
    return result


async def refund_purchase(guild_id: int, purchase_id: int, *, reason: str) -> Optional[int]:
    """Annule un achat : argent rendu, exemplaire remis en stock. Renvoie le nouveau solde."""
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = (
                await session.execute(
                    select(EcoPurchase).where(EcoPurchase.id == purchase_id).with_for_update()
                )
            ).scalar_one_or_none()
            if row is None or row.guild_id != guild_id or row.end_reason == "refunded":
                return None
            if row.item_id is not None:
                item = (
                    await session.execute(
                        select(EcoShopItem).where(EcoShopItem.id == row.item_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if item is not None and item.stock is not None:
                    item.stock += 1
            account = await _locked_account(session, guild_id, row.user_id, create=True)
            account.balance += row.price
            row.ended_at, row.end_reason = _utcnow(), "refunded"
            _log_transaction(
                session, guild_id=guild_id, user_id=row.user_id, type_=EcoTransactionType.SHOP_REFUND,
                amount=row.price, balance_after=account.balance, actor_id=None,
                reason=f"Remboursement : {row.item_name} ({reason})",
            )
            new_balance, user_id = account.balance, row.user_id
    forget_exp_boost(guild_id, user_id)
    return new_balance


async def best_seller(guild_id: int, item_ids: Iterable[int]) -> Optional[tuple[int, int]]:
    """Article le plus vendu parmi `item_ids` : (item_id, nombre de ventes), None si aucune vente.

    Les achats remboursés ne comptent pas. En cas d'égalité, le plus ancien article.
    """
    ids = list(item_ids)
    if not ids:
        return None
    sales = func.count(EcoPurchase.id)
    async with get_session() as session:
        row = (
            await session.execute(
                select(EcoPurchase.item_id, sales)
                .where(
                    EcoPurchase.guild_id == guild_id,
                    EcoPurchase.item_id.in_(ids),
                    or_(EcoPurchase.end_reason.is_(None), EcoPurchase.end_reason != "refunded"),
                )
                .group_by(EcoPurchase.item_id)
                .order_by(sales.desc(), EcoPurchase.item_id.asc())
                .limit(1)
            )
        ).first()
    return (row[0], row[1]) if row else None


# ============================================================
# 🎒 Inventaire
# ============================================================

def _active_filter(now: datetime):
    return (
        EcoPurchase.ended_at.is_(None),
        or_(EcoPurchase.expires_at.is_(None), EcoPurchase.expires_at > now),
    )


async def get_inventory(guild_id: int, user_id: int) -> list[dict]:
    """Achats actifs d'un membre (objets, rôles, rôles temporaires et boosts en cours)."""
    now = _utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(EcoPurchase)
                .where(EcoPurchase.guild_id == guild_id, EcoPurchase.user_id == user_id, *_active_filter(now))
                .order_by(EcoPurchase.created_at.asc(), EcoPurchase.id.asc())
            )
        ).scalars().all()
    return [r.to_dict() for r in rows]


async def use_item(guild_id: int, user_id: int, purchase_id: int) -> dict:
    """« Utiliser » un objet : il quitte l'inventaire. Renvoie l'achat."""
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = (
                await session.execute(
                    select(EcoPurchase).where(EcoPurchase.id == purchase_id).with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if (row is None or row.guild_id != guild_id or row.user_id != user_id
                    or row.item_type != EcoShopItemType.ITEM or not row.usable):
                raise ShopError("Cet objet n'est **pas utilisable**.")
            if row.ended_at is not None:
                raise ShopError("Cet objet a **déjà été utilisé**.")
            row.ended_at, row.end_reason = _utcnow(), "used"
            await session.flush()
            return row.to_dict()


async def active_boost_multiplier(session, guild_id: int, user_id: int, target: str = "daily") -> int:
    """Multiplicateur en cours pour cette cible (1 si aucun boost). Utilisé par claim_daily."""
    boost = await _active_boost(session, guild_id, user_id, _utcnow(), target)
    return boost.multiplier if boost is not None and boost.multiplier else 1


# Cache du boost d'EXP : l'EXP est gagnée à chaque message, on évite une
# requête à chaque fois. (guild, membre) → (multiplicateur, valable jusqu'à
# [time.monotonic]). Valable 60 s maximum, et jamais au-delà de la fin du
# boost. Vidé à l'achat, au remboursement et au départ du membre.
EXP_BOOST_CACHE_SECONDS = 60
_exp_boost_cache: dict[tuple[int, int], tuple[int, float]] = {}


def forget_exp_boost(guild_id: int, user_id: int) -> None:
    _exp_boost_cache.pop((guild_id, user_id), None)


async def exp_boost_multiplier(guild_id: int, user_id: int) -> int:
    """Multiplicateur des gains d'EXP (1 si aucun boost d'EXP actif)."""
    key = (guild_id, user_id)
    cached = _exp_boost_cache.get(key)
    mono = time.monotonic()
    if cached is not None and cached[1] > mono:
        return cached[0]
    now = _utcnow()
    async with get_session() as session:
        boost = await _active_boost(session, guild_id, user_id, now, "exp")
    mult = boost.multiplier if boost is not None and boost.multiplier else 1
    ttl = EXP_BOOST_CACHE_SECONDS
    if boost is not None:
        ttl = min(ttl, max(0.0, (_as_aware_utc(boost.expires_at) - now).total_seconds()))
    if len(_exp_boost_cache) > 10_000:
        _exp_boost_cache.clear()
    _exp_boost_cache[key] = (mult, mono + ttl)
    return mult


# ============================================================
# ⏳ Expirations / départs
# ============================================================

async def due_expirations(limit: int = 100) -> list[dict]:
    """Rôles temporaires et boosts arrivés à échéance, pas encore traités."""
    now = _utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(EcoPurchase)
                .where(EcoPurchase.ended_at.is_(None), EcoPurchase.expires_at.is_not(None),
                       EcoPurchase.expires_at <= now)
                .order_by(EcoPurchase.expires_at.asc())
                .limit(limit)
            )
        ).scalars().all()
    return [r.to_dict() for r in rows]


async def end_purchase(purchase_id: int, reason: str) -> None:
    async with get_session() as session:
        row = await session.get(EcoPurchase, purchase_id)
        if row is not None and row.ended_at is None:
            row.ended_at, row.end_reason = _utcnow(), reason


async def role_still_owed(guild_id: int, user_id: int, role_id: int, *, exclude_id: int) -> bool:
    """Un autre achat actif donne-t-il encore ce rôle au membre ? (alors on ne le retire pas)."""
    now = _utcnow()
    async with get_session() as session:
        found = (
            await session.execute(
                select(EcoPurchase.id).where(
                    EcoPurchase.guild_id == guild_id, EcoPurchase.user_id == user_id,
                    EcoPurchase.role_id == role_id, EcoPurchase.id != exclude_id, *_active_filter(now),
                ).limit(1)
            )
        ).first()
    return found is not None


async def clear_member_purchases(guild_id: int, user_id: int) -> int:
    """Départ du serveur : l'inventaire est perdu (achats actifs terminés). Renvoie le nombre."""
    now = _utcnow()
    async with _get_lock(guild_id):
        async with get_session() as session:
            rows = (
                await session.execute(
                    select(EcoPurchase).where(
                        EcoPurchase.guild_id == guild_id, EcoPurchase.user_id == user_id,
                        EcoPurchase.ended_at.is_(None),
                    )
                )
            ).scalars().all()
            for row in rows:
                row.ended_at, row.end_reason = now, "left"
    forget_exp_boost(guild_id, user_id)
    return len(rows)


async def guild_ids_with_active_purchases() -> set[int]:
    async with get_session() as session:
        return set((await session.execute(
            select(EcoPurchase.guild_id).where(EcoPurchase.ended_at.is_(None)).distinct()
        )).scalars().all())


async def users_with_active_purchases(guild_id: int) -> list[int]:
    async with get_session() as session:
        return list(
            (
                await session.execute(
                    select(EcoPurchase.user_id).where(
                        EcoPurchase.guild_id == guild_id, EcoPurchase.ended_at.is_(None)
                    ).distinct()
                )
            ).scalars().all()
        )


# ============================================================
# 🎁 Articles offerts (/eco inv_admin, /eco drop) et gestion admin
# ============================================================

GRANT_SOURCES = ("admin", "drop")


async def _grant_problem(session, item: dict, user_id: int, roles: set[int], now: datetime) -> Optional[str]:
    """Raison pour laquelle cet article ne peut pas être OFFERT à ce membre (None si OK).

    Article offert : gratuit, ne touche ni au stock ni à la limite par membre,
    et peut être un article masqué. Restent bloquants : article incomplet,
    rôle déjà possédé, boost du même type déjà actif.
    """
    if item_problem(item):
        return "Cet article est **incomplet** (cf. /eco articles)."
    if item["type"] in ("role", "temp_role") and item["role_id"] in roles:
        return f"Ce membre a **déjà** le rôle <@&{item['role_id']}>."
    if item["type"] == "boost":
        active = await _active_boost(session, item["guild_id"], user_id, now, item.get("boost_target") or "daily")
        if active is not None:
            ts = int(_as_aware_utc(active.expires_at).timestamp())
            label = BOOST_TARGETS.get(active.boost_target, (active.boost_target,))[0]
            return f"Ce membre a déjà un **boost {label}** actif (fin <t:{ts}:R>)."
    return None


async def check_grant(guild_id: int, user_id: int, item: dict, *, member_role_ids: Iterable[int]) -> Optional[str]:
    async with get_session() as session:
        return await _grant_problem(session, item, user_id, set(member_role_ids), _utcnow())


async def grant_item(guild_id: int, user_id: int, item_id: int, *, member_role_ids: Iterable[int],
                     source: str) -> dict:
    """Ajoute gratuitement un exemplaire de l'article à l'inventaire. Renvoie l'achat créé.

    Le rôle (article rôle / rôle temporaire) est à donner par l'appelant
    (cf. utils/eco_inventory.py), qui annule l'ajout si Discord refuse.
    """
    if source not in GRANT_SOURCES:
        raise ValueError(f"source inconnue : {source!r}")
    roles = set(member_role_ids)
    async with _get_lock(guild_id):
        async with get_session() as session:
            item = await session.get(EcoShopItem, item_id)
            if item is None or item.guild_id != guild_id:
                raise ShopError("Cet article **n'existe plus**.")
            now = _utcnow()
            problem = await _grant_problem(session, item.to_dict(), user_id, roles, now)
            if problem:
                raise ShopError(problem)
            expires_at = None
            if item.type in (EcoShopItemType.TEMP_ROLE, EcoShopItemType.BOOST):
                expires_at = now + timedelta(seconds=item.duration_seconds)
            row = EcoPurchase(
                guild_id=guild_id, user_id=user_id, item_id=item.id, item_type=item.type,
                item_name=item.name, item_emoji=item.emoji, price=0,
                role_id=item.role_id if item.type in (EcoShopItemType.ROLE, EcoShopItemType.TEMP_ROLE) else None,
                multiplier=item.multiplier if item.type == EcoShopItemType.BOOST else None,
                boost_target=item.boost_target if item.type == EcoShopItemType.BOOST else "daily",
                usable=bool(item.usable) if item.type == EcoShopItemType.ITEM else False,
                expires_at=expires_at, source=source,
            )
            session.add(row)
            await session.flush()
            result = row.to_dict()
    forget_exp_boost(guild_id, user_id)
    return result


async def revoke_purchase(guild_id: int, purchase_id: int, *, reason: str = "admin_removed") -> Optional[dict]:
    """Retire un élément de l'inventaire (sans remboursement). None s'il n'est plus actif."""
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = (
                await session.execute(
                    select(EcoPurchase).where(EcoPurchase.id == purchase_id).with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if row is None or row.guild_id != guild_id or row.ended_at is not None:
                return None
            row.ended_at, row.end_reason = _utcnow(), reason
            await session.flush()
            result = row.to_dict()
    forget_exp_boost(guild_id, result["user_id"])
    return result


async def reset_inventory(guild_id: int, user_id: int) -> list[dict]:
    """Vide l'inventaire actif d'un membre (sans remboursement). Renvoie les éléments retirés."""
    now = _utcnow()
    async with _get_lock(guild_id):
        async with get_session() as session:
            rows = (
                await session.execute(
                    select(EcoPurchase).where(
                        EcoPurchase.guild_id == guild_id, EcoPurchase.user_id == user_id, *_active_filter(now),
                    ).with_for_update()
                )
            ).scalars().all()
            for row in rows:
                row.ended_at, row.end_reason = now, "admin_reset"
            await session.flush()
            result = [r.to_dict() for r in rows]
    forget_exp_boost(guild_id, user_id)
    return result


async def inventory_summary(guild_id: int, *, present_ids: Optional[set[int]] = None) -> list[dict]:
    """Éléments actuellement dans les inventaires, groupés par article (du plus courant au moins courant).

    [{"name", "emoji", "type", "count", "holders"}]
    """
    now = _utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(EcoPurchase.item_name, EcoPurchase.item_emoji, EcoPurchase.item_type, EcoPurchase.user_id)
                .where(EcoPurchase.guild_id == guild_id, *_active_filter(now))
            )
        ).all()
    groups: dict[tuple, dict] = {}
    for name, emoji, type_, uid in rows:
        if present_ids is not None and uid not in present_ids:
            continue
        key = (name, emoji, type_.value if hasattr(type_, "value") else str(type_))
        g = groups.setdefault(key, {"name": name, "emoji": emoji, "type": key[2], "count": 0, "holders": set()})
        g["count"] += 1
        g["holders"].add(uid)
    out = sorted(groups.values(), key=lambda g: (-g["count"], g["name"].lower()))
    for g in out:
        g["holders"] = len(g["holders"])
    return out
