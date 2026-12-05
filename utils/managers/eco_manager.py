"""
utils/managers/eco_manager.py — Système d'économie (/eco).

Config par serveur (daily, classement, monnaie, salon de logs), solde par
(serveur, membre), /eco daily avec cooldown glissant de 24h, historique
append-only des mouvements, remise à 0 au départ d'un membre.

Concurrence — deux niveaux :
  1. Verrou de LIGNE en base (SELECT ... FOR UPDATE) sur chaque compte
     modifié : deux opérations sur le même compte sont sérialisées par
     PostgreSQL, même si plusieurs processus (bot + API séparée, shards…)
     tournent un jour. C'est ce qui rend sûrs les futurs transferts
     (/eco pay) et achats boutique. Pour plusieurs comptes dans la même
     opération, toujours verrouiller dans l'ordre croissant des user_id
     (évite les interblocages) — cf. _locked_account.
  2. Verrou asyncio PAR GUILD dans le processus : évite d'empiler des
     transactions qui attendraient le même verrou de ligne (et sert aussi
     en SQLite, qui ne connaît pas FOR UPDATE, pour les tests).
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from sqlalchemy import delete, func, select

from utils.db.models.eco import (
    DEFAULT_CURRENCY_NAME,
    DEFAULT_CURRENCY_SYMBOL,
    DEFAULT_DAILY_AMOUNT,
    DEFAULT_LEADERBOARD_ENABLED,
    DEFAULT_PAY_ENABLED,
    EcoAccount,
    EcoActivityTotal,
    EcoConfig,
    EcoTransactionLog,
    EcoTransactionType,
)
from utils.db.session import get_session

DAILY_COOLDOWN = timedelta(hours=24)

MAX_DAILY_AMOUNT = 1_000_000
MAX_GESTION_AMOUNT = 1_000_000_000
MAX_PAY_AMOUNT = 1_000_000_000
PAY_MESSAGE_MAX = 200

CURRENCY_NAME_MAX = 32
CURRENCY_SYMBOL_TEXT_MAX = 10


class EcoError(Exception):
    """Erreur métier /eco destinée à être affichée telle quelle à l'utilisateur."""


class InsufficientBalanceError(EcoError):
    """Retrait admin supérieur au solde du membre (rien n'est retiré)."""

    def __init__(self, balance: int, requested: int) -> None:
        self.balance, self.requested = balance, requested
        super().__init__("Solde insuffisant pour ce retrait.")


class DailyCooldownError(EcoError):
    """/eco daily déjà réclamé, encore en cooldown."""

    def __init__(self, retry_after: timedelta) -> None:
        self.retry_after = retry_after
        super().__init__(
            f"Prochain /eco daily disponible dans {retry_after}."
        )


@dataclass
class EcoMutationResult:
    """Résultat d'une mutation de solde (daily/admin_add/admin_remove)."""

    guild_id: int
    user_id: int
    old_balance: int
    new_balance: int
    amount_applied: int  # delta réellement appliqué (peut différer du montant demandé, cf. clamp à 0)
    multiplier: int = 1  # /eco daily : boost de la boutique appliqué (1 = aucun)


@dataclass
class EcoTransferResult:
    """Résultat d'un don /eco pay."""

    guild_id: int
    sender_id: int
    receiver_id: int
    amount: int
    sender_old: int
    sender_new: int
    receiver_old: int
    receiver_new: int


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_utc(dt: datetime) -> datetime:
    """Normalise un datetime en aware-UTC (SQLite renvoie des datetimes naïfs)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


# ============================================================
# 💱 Monnaie / montants
# ============================================================

def format_amount(amount: int, symbol: str = DEFAULT_CURRENCY_SYMBOL) -> str:
    """Formatage FR d'un montant : 98821 -> '98 821 $' / '98 821 🪙' (-50 -> '-50 $').

    `symbol` = currency_symbol de la config du serveur. Partagé par toutes
    les views /eco pour un affichage cohérent partout.
    """
    sign = "-" if amount < 0 else ""
    return f"{sign}{abs(amount):,} {symbol}".replace(",", " ")


def money(amount: int, cfg: dict) -> str:
    """Raccourci : format_amount avec le symbole de la config du serveur."""
    return format_amount(amount, cfg.get("currency_symbol") or DEFAULT_CURRENCY_SYMBOL)


_SPACES = re.compile(r"[\s  _]+")


def parse_amount(raw: str, *, maximum: int) -> int:
    """Lit un montant saisi par un humain : '1500', '1 500', '1_500'.

    Lève EcoError (message prêt à afficher) si ce n'est pas un entier
    strictement positif inférieur ou égal à `maximum`.
    """
    cleaned = _SPACES.sub("", raw or "")
    if not cleaned.isdigit():
        raise EcoError("Le montant doit être un **nombre entier** (ex : `1500` ou `1 500`).")
    n = int(cleaned)
    if n <= 0:
        raise EcoError("Le montant doit être **strictement positif**.")
    if n > maximum:
        limit = f"{maximum:,}".replace(",", " ")
        raise EcoError(f"Le montant doit être **inférieur ou égal à {limit}**.")
    return n


# Caractères refusés dans le nom/symbole : markdown, mentions, sauts de ligne.
_FORBIDDEN_CHARS = re.compile(r"[<>@#*_~`|\\\n\r]")
_CUSTOM_EMOJI = re.compile(r"^<(a?):(\w{2,32}):(\d{15,25})>$")
_EMOJI_NAME = re.compile(r"^:?(\w{2,32}):?$")


def normalize_currency_name(raw: str) -> str:
    """Valide le nom de la monnaie ('GuideCoins', 'Pièces d'or'…)."""
    name = " ".join((raw or "").split())
    if not name:
        raise EcoError("Le **nom** de la monnaie ne peut pas être vide.")
    if len(name) > CURRENCY_NAME_MAX:
        raise EcoError(f"Le **nom** de la monnaie fait {CURRENCY_NAME_MAX} caractères maximum.")
    if _FORBIDDEN_CHARS.search(name):
        raise EcoError("Le **nom** de la monnaie ne peut pas contenir `< > @ # * _ ~ ` | \\`.")
    return name


def normalize_currency_symbol(
    raw: str,
    *,
    guild_emojis: Iterable = (),
    get_emoji: Optional[Callable[[int], object]] = None,
) -> str:
    """Valide le symbole de la monnaie et le renvoie sous forme affichable.

    Accepte :
      - un emoji personnalisé "<:nom:id>" / "<a:nom:id>" que le bot peut
        utiliser (présent sur ce serveur, ou connu via get_emoji) ;
      - le NOM d'un emoji du serveur ("piece" ou ":piece:") — pratique car
        on ne peut pas choisir un emoji perso dans une fenêtre de saisie ;
      - un emoji Unicode ou un court texte ("$", "€", "🪙", "pts").
    """
    s = (raw or "").strip()
    if not s:
        raise EcoError("Le **symbole** de la monnaie ne peut pas être vide.")

    emojis = list(guild_emojis)

    m = _CUSTOM_EMOJI.match(s)
    if m:
        emoji_id = int(m.group(3))
        known = any(getattr(e, "id", None) == emoji_id for e in emojis)
        if not known and get_emoji is not None:
            known = get_emoji(emoji_id) is not None
        if not known:
            raise EcoError("Je n'ai pas accès à cet **emoji**. Utilise un emoji de ce serveur.")
        return f"<{m.group(1)}:{m.group(2)}:{emoji_id}>"

    m = _EMOJI_NAME.match(s)
    if m:
        for e in emojis:
            if getattr(e, "name", None) == m.group(1):
                return str(e)
        if s.startswith(":"):
            raise EcoError(f"Aucun emoji nommé `{m.group(1)}` sur ce serveur.")

    if len(s) > CURRENCY_SYMBOL_TEXT_MAX or any(c.isspace() for c in s) or _FORBIDDEN_CHARS.search(s) or ":" in s:
        raise EcoError(
            "Le **symbole** doit être un emoji (ex : 🪙, ou le nom d'un emoji du serveur) "
            f"ou un court texte sans espace ({CURRENCY_SYMBOL_TEXT_MAX} caractères maximum, ex : `$`, `€`, `pts`)."
        )
    return s


# ============================================================
# 🔒 Verrous par guild (dans le processus)
# ============================================================

_locks: dict[int, asyncio.Lock] = {}


def _get_lock(guild_id: int) -> asyncio.Lock:
    """Retourne (ou crée) un Lock asyncio unique par guild."""
    lock = _locks.get(guild_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[guild_id] = lock
    return lock


# ============================================================
# ⚙️ Configuration (par guild)
# ============================================================

CACHE_TTL_SECONDS = 60

DEFAULT_CONFIG: dict = {
    "daily_amount": DEFAULT_DAILY_AMOUNT,
    "leaderboard_enabled": DEFAULT_LEADERBOARD_ENABLED,
    "currency_name": DEFAULT_CURRENCY_NAME,
    "currency_symbol": DEFAULT_CURRENCY_SYMBOL,
    "log_channel_id": None,
    "pay_enabled": DEFAULT_PAY_ENABLED,
    # Gains par activité (0 = désactivé).
    "money_per_message": 0,
    "money_per_voice_minute": 0,
    # /eco config_shop (None = GuideOn).
    "shop_title": None,
    "shop_description": None,
    "shop_color": None,
    "shop_image_url": None,
}

MAX_ACTIVITY_GAIN = 100_000  # par message / par minute en vocal

_config_cache: dict[int, tuple[dict, float]] = {}
_config_cache_lock = asyncio.Lock()


def _default_config() -> dict:
    return DEFAULT_CONFIG.copy()


async def load_eco_config(guild_id: int) -> dict:
    """Charge la config /eco d'un serveur (cache 60s)."""
    now = time.monotonic()
    cached = _config_cache.get(guild_id)
    if cached is not None and (now - cached[1]) < CACHE_TTL_SECONDS:
        return cached[0].copy()

    async with get_session() as session:
        row = await session.get(EcoConfig, guild_id)
        cfg = row.to_dict() if row is not None else _default_config()

    _config_cache[guild_id] = (cfg, now)
    return cfg.copy()


async def save_eco_config(guild_id: int, partial: dict) -> dict:
    """Sauvegarde (partiellement) la config /eco d'un serveur.

    Les valeurs doivent déjà être validées (normalize_currency_*,
    parse_amount…) : cette fonction ne fait que filtrer les clés connues.
    """
    allowed = set(DEFAULT_CONFIG.keys())
    clean = {k: v for k, v in partial.items() if k in allowed}

    async with _config_cache_lock:
        async with get_session() as session:
            row = await session.get(EcoConfig, guild_id)
            if row is None:
                merged = {**_default_config(), **clean}
                row = EcoConfig(guild_id=guild_id, **merged)
                session.add(row)
            else:
                for key, value in clean.items():
                    setattr(row, key, value)
            await session.flush()
            result = row.to_dict()

        _config_cache[guild_id] = (result, time.monotonic())

    return result.copy()


async def reset_eco_config(guild_id: int) -> dict:
    """Remet la config aux valeurs par défaut."""
    return await save_eco_config(guild_id, _default_config())


async def delete_eco_config(guild_id: int) -> bool:
    """Supprime la config d'un serveur."""
    async with _config_cache_lock:
        async with get_session() as session:
            res = await session.execute(
                delete(EcoConfig).where(EcoConfig.guild_id == guild_id)
            )
            deleted = res.rowcount > 0
        _config_cache.pop(guild_id, None)
    return deleted


# ============================================================
# 💰 Comptes / Solde
# ============================================================

def _insert_ignore(session, guild_id: int, user_id: int):
    """INSERT ... ON CONFLICT DO NOTHING (PostgreSQL en prod, SQLite en test)."""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    now = _utcnow()
    return (
        insert(EcoAccount)
        .values(guild_id=guild_id, user_id=user_id, balance=0, created_at=now, updated_at=now)
        .on_conflict_do_nothing(index_elements=["guild_id", "user_id"])
    )


async def _locked_account(session, guild_id: int, user_id: int, *, create: bool) -> Optional[EcoAccount]:
    """Compte verrouillé (SELECT ... FOR UPDATE) jusqu'à la fin de la transaction.

    create=True : crée le compte s'il n'existe pas (sans risque de doublon
    si deux processus le créent en même temps, grâce à ON CONFLICT).
    """
    stmt = (
        select(EcoAccount)
        .where(EcoAccount.guild_id == guild_id, EcoAccount.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None and create:
        await session.execute(_insert_ignore(session, guild_id, user_id))
        row = (await session.execute(stmt)).scalar_one()
    return row


async def get_balance(guild_id: int, user_id: int) -> dict:
    """Solde d'un membre sur CE serveur (0 si jamais crédité — pas de ligne créée en lecture)."""
    async with get_session() as session:
        row = await session.get(EcoAccount, (guild_id, user_id))
        if row is None:
            return {"guild_id": guild_id, "user_id": user_id, "balance": 0, "last_daily_at": None}
        return row.to_dict()


async def get_rank(guild_id: int, user_id: int) -> Optional[int]:
    """Rang d'un membre dans le classement (ex aequo = même rang), None si solde à 0."""
    async with get_session() as session:
        balance = (
            await session.execute(
                select(EcoAccount.balance).where(EcoAccount.guild_id == guild_id, EcoAccount.user_id == user_id)
            )
        ).scalar_one_or_none()
        if not balance:
            return None
        above = (
            await session.execute(
                select(func.count()).select_from(EcoAccount)
                .where(EcoAccount.guild_id == guild_id, EcoAccount.balance > balance)
            )
        ).scalar_one()
    return above + 1


def _log_transaction(
    session,
    *,
    guild_id: int,
    user_id: int,
    type_: EcoTransactionType,
    amount: int,
    balance_after: int,
    actor_id: Optional[int],
    reason: Optional[str],
    counterparty_id: Optional[int] = None,
) -> None:
    session.add(
        EcoTransactionLog(
            guild_id=guild_id,
            user_id=user_id,
            type=type_,
            amount=amount,
            balance_after=balance_after,
            actor_id=actor_id,
            reason=reason,
            counterparty_id=counterparty_id,
        )
    )


async def admin_add(
    guild_id: int,
    user_id: int,
    amount: int,
    *,
    actor_id: int,
    reason: Optional[str] = None,
) -> EcoMutationResult:
    """/eco gestion : un admin crédite un membre. `amount` doit être > 0."""
    amount = int(amount)
    if amount <= 0:
        raise ValueError("amount doit être strictement positif pour admin_add().")

    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await _locked_account(session, guild_id, user_id, create=True)
            old_balance = row.balance
            new_balance = old_balance + amount
            row.balance = new_balance
            _log_transaction(
                session,
                guild_id=guild_id,
                user_id=user_id,
                type_=EcoTransactionType.ADMIN_ADD,
                amount=amount,
                balance_after=new_balance,
                actor_id=actor_id,
                reason=reason,
            )

    return EcoMutationResult(guild_id, user_id, old_balance, new_balance, amount)


async def admin_remove(
    guild_id: int,
    user_id: int,
    amount: int,
    *,
    actor_id: int,
    reason: Optional[str] = None,
) -> EcoMutationResult:
    """/eco gestion : un admin débite un membre. `amount` doit être > 0.

    Refus (rien n'est écrit, ni compte ni historique) :
      - EcoError si le membre n'a rien ;
      - InsufficientBalanceError si `amount` > solde (l'admin doit saisir
        un montant inférieur ou égal au solde : pas de retrait partiel
        silencieux, pas de dette).
    """
    amount = int(amount)
    if amount <= 0:
        raise ValueError("amount doit être strictement positif pour admin_remove().")

    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await _locked_account(session, guild_id, user_id, create=False)
            if row is None or row.balance <= 0:
                raise EcoError("Ce membre n'a **pas d'argent** à retirer.")
            old_balance = row.balance
            if amount > old_balance:
                raise InsufficientBalanceError(old_balance, amount)
            new_balance = old_balance - amount
            applied = -amount
            row.balance = new_balance
            _log_transaction(
                session,
                guild_id=guild_id,
                user_id=user_id,
                type_=EcoTransactionType.ADMIN_REMOVE,
                amount=applied,
                balance_after=new_balance,
                actor_id=actor_id,
                reason=reason,
            )

    return EcoMutationResult(guild_id, user_id, old_balance, new_balance, applied)


async def claim_daily(guild_id: int, user_id: int) -> EcoMutationResult:
    """/eco daily : crédite daily_amount (config du serveur) si le cooldown glissant
    de 24h depuis la dernière réclamation est écoulé.

    Un boost actif acheté en boutique multiplie le montant (cf.
    eco_shop_manager.active_boost_multiplier).

    Lève DailyCooldownError (avec le temps restant) si trop tôt.
    """
    from utils.managers.eco_shop_manager import active_boost_multiplier  # import local : évite un import circulaire

    config = await load_eco_config(guild_id)

    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await _locked_account(session, guild_id, user_id, create=True)
            now = _utcnow()

            if row.last_daily_at is not None:
                elapsed = now - _as_aware_utc(row.last_daily_at)
                if elapsed < DAILY_COOLDOWN:
                    raise DailyCooldownError(DAILY_COOLDOWN - elapsed)

            multiplier = await active_boost_multiplier(session, guild_id, user_id)
            daily_amount = config["daily_amount"] * multiplier
            old_balance = row.balance
            new_balance = old_balance + daily_amount
            row.balance = new_balance
            row.last_daily_at = now
            _log_transaction(
                session,
                guild_id=guild_id,
                user_id=user_id,
                type_=EcoTransactionType.DAILY,
                amount=daily_amount,
                balance_after=new_balance,
                actor_id=None,
                reason=f"Boost x{multiplier}" if multiplier > 1 else None,
            )

    return EcoMutationResult(guild_id, user_id, old_balance, new_balance, daily_amount, multiplier)


# ============================================================
# 💸 Dons entre membres (/eco pay)
# ============================================================

async def transfer(
    guild_id: int,
    sender_id: int,
    receiver_id: int,
    amount: int,
    *,
    message: Optional[str] = None,
) -> EcoTransferResult:
    """/eco pay : l'envoyeur donne `amount` au receveur, de façon atomique.

    - Les DEUX comptes sont verrouillés en base, toujours dans l'ordre
      croissant des user_id (deux dons croisés A→B et B→A ne peuvent pas
      s'interbloquer).
    - Le solde de l'envoyeur est revérifié SOUS verrou : pas de solde
      négatif possible, même avec des clics simultanés.
    - Deux lignes d'historique : TRANSFER_OUT (envoyeur, montant négatif)
      et TRANSFER_IN (receveur), chacune avec l'autre membre en
      counterparty_id. `message` est enregistré comme raison.
    - Les vérifications « dons activés » et « receveur toujours membre »
      sont faites par l'appelant (elles dépendent de Discord / config).
    """
    amount = int(amount)
    if amount <= 0:
        raise EcoError("Le montant doit être **strictement positif**.")
    if amount > MAX_PAY_AMOUNT:
        raise EcoError("Ce montant est **trop élevé**.")
    if sender_id == receiver_id:
        raise EcoError("Tu ne peux pas te faire un **don à toi-même**.")
    message = (message or "").strip()[:PAY_MESSAGE_MAX] or None

    async with _get_lock(guild_id):
        async with get_session() as session:
            first, second = sorted((sender_id, receiver_id))
            rows = {
                first: await _locked_account(session, guild_id, first, create=(first == receiver_id)),
                second: await _locked_account(session, guild_id, second, create=(second == receiver_id)),
            }
            sender, receiver = rows[sender_id], rows[receiver_id]

            sender_old = sender.balance if sender is not None else 0
            if sender is None or sender_old < amount:
                raise EcoError("Ton **solde** est insuffisant pour ce don.")

            receiver_old = receiver.balance
            sender.balance = sender_old - amount
            receiver.balance = receiver_old + amount

            _log_transaction(
                session, guild_id=guild_id, user_id=sender_id, type_=EcoTransactionType.TRANSFER_OUT,
                amount=-amount, balance_after=sender.balance, actor_id=sender_id, reason=message,
                counterparty_id=receiver_id,
            )
            _log_transaction(
                session, guild_id=guild_id, user_id=receiver_id, type_=EcoTransactionType.TRANSFER_IN,
                amount=amount, balance_after=receiver.balance, actor_id=sender_id, reason=message,
                counterparty_id=sender_id,
            )
            result = EcoTransferResult(
                guild_id, sender_id, receiver_id, amount,
                sender_old, sender.balance, receiver_old, receiver.balance,
            )

    return result


# ============================================================
# 🚪 Départs
# ============================================================

async def wipe_member(guild_id: int, user_id: int, *, reason: str = "Départ du serveur") -> int:
    """Remet le solde d'un membre à 0 (départ du serveur). Renvoie le montant perdu.

    La ligne du compte est CONSERVÉE (avec last_daily_at) : supprimer le
    compte permettrait de quitter/revenir pour réclamer un nouveau daily.
    Une ligne MEMBER_LEFT est ajoutée à l'historique (traçabilité).
    Rien n'est écrit si le solde est déjà à 0.
    """
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await _locked_account(session, guild_id, user_id, create=False)
            if row is None or row.balance <= 0:
                return 0
            lost = row.balance
            row.balance = 0
            _log_transaction(
                session,
                guild_id=guild_id,
                user_id=user_id,
                type_=EcoTransactionType.MEMBER_LEFT,
                amount=-lost,
                balance_after=0,
                actor_id=None,
                reason=reason,
            )
    return lost


async def guild_ids_with_balances() -> set[int]:
    """Serveurs où au moins un membre a un solde > 0 (rattrapage des départs au démarrage)."""
    async with get_session() as session:
        return set((await session.execute(
            select(EcoAccount.guild_id).where(EcoAccount.balance > 0).distinct()
        )).scalars().all())


async def find_departed(guild_id: int, present_ids: Iterable[int]) -> list[int]:
    """Membres ayant un solde > 0 sur le serveur mais absents de `present_ids`.

    À n'appeler qu'avec la liste COMPLÈTE des membres (guild.chunked), sinon
    on remettrait à 0 des membres simplement absents du cache.
    """
    present = set(present_ids)
    async with get_session() as session:
        ids = (
            await session.execute(
                select(EcoAccount.user_id).where(EcoAccount.guild_id == guild_id, EcoAccount.balance > 0)
            )
        ).scalars().all()
    return [uid for uid in ids if uid not in present]


# ============================================================
# 🏆 Classement
# ============================================================

async def get_leaderboard(guild_id: int, limit: int = 10, offset: int = 0) -> list[tuple[int, dict]]:
    """Classement des membres ayant un solde > 0, trié en base par solde décroissant.

    Ordre stable en cas d'égalité (user_id croissant) ; le rang ex aequo
    est calculé à l'affichage (cf. views/eco/leaderboard_view.py).
    """
    stmt = (
        select(EcoAccount)
        .where(EcoAccount.guild_id == guild_id, EcoAccount.balance > 0)
        .order_by(EcoAccount.balance.desc(), EcoAccount.user_id.asc())
        .offset(offset)
    )
    if limit:
        stmt = stmt.limit(limit)
    async with get_session() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [(r.user_id, r.to_dict()) for r in rows]


async def count_ranked(guild_id: int) -> int:
    """Nombre de membres classés (solde > 0) sur le serveur."""
    async with get_session() as session:
        return (
            await session.execute(
                select(func.count()).select_from(EcoAccount)
                .where(EcoAccount.guild_id == guild_id, EcoAccount.balance > 0)
            )
        ).scalar_one()


# ============================================================
# 📜 Historique (support pour un futur /eco historique)
# ============================================================

async def get_transaction_history(guild_id: int, user_id: int, limit: int = 20) -> list[dict]:
    """Derniers mouvements d'un membre sur ce serveur, du plus récent au plus ancien."""
    async with get_session() as session:
        rows = (
            await session.execute(
                select(EcoTransactionLog)
                .where(
                    EcoTransactionLog.guild_id == guild_id,
                    EcoTransactionLog.user_id == user_id,
                )
                .order_by(EcoTransactionLog.created_at.desc(), EcoTransactionLog.id.desc())
                .limit(limit)
            )
        ).scalars().all()
    return [r.to_dict() for r in rows]



# ============================================================
# 🗓️ Jour courant (heure de Paris)
# ============================================================

def _paris_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Paris")
    except Exception:  # base des fuseaux absente : on reste en UTC
        return timezone.utc


def today_start_utc(now: Optional[datetime] = None) -> datetime:
    """Minuit (heure de Paris) du jour courant, en UTC."""
    tz = _paris_tz()
    local = (now or _utcnow()).astimezone(tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def today_paris(now: Optional[datetime] = None):
    return (now or _utcnow()).astimezone(_paris_tz()).date()


# ============================================================
# 💬 Gains par activité (messages / vocal)
# ============================================================

async def credit_activity(guild_id: int, user_id: int, amount: int, *, kind: str) -> Optional[EcoMutationResult]:
    """Crédite un gain d'activité (`kind` = "message" ou "voice").

    Pas de ligne d'historique par message (trop de volume) : le total du
    jour est cumulé dans EcoActivityTotal (pour /eco top).
    """
    amount = int(amount)
    if amount <= 0:
        return None
    day = today_paris()
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await _locked_account(session, guild_id, user_id, create=True)
            old = row.balance
            row.balance = old + amount
            total = await session.get(EcoActivityTotal, (guild_id, day), with_for_update=True)
            if total is None:
                total = EcoActivityTotal(guild_id=guild_id, day=day, message_amount=0, voice_amount=0)
                session.add(total)
            if kind == "voice":
                total.voice_amount = (total.voice_amount or 0) + amount
            else:
                total.message_amount = (total.message_amount or 0) + amount
            new = row.balance
    return EcoMutationResult(guild_id, user_id, old, new, amount)


async def credit_drop(guild_id: int, user_id: int, amount: int, *, drop_id: int, actor_id: Optional[int]) -> EcoMutationResult:
    """Argent récupéré dans un /eco drop (historique : type « drop »)."""
    amount = int(amount)
    async with _get_lock(guild_id):
        async with get_session() as session:
            row = await _locked_account(session, guild_id, user_id, create=True)
            old = row.balance
            row.balance = old + amount
            _log_transaction(
                session, guild_id=guild_id, user_id=user_id, type_=EcoTransactionType.DROP,
                amount=amount, balance_after=row.balance, actor_id=actor_id, reason=f"Drop n°{drop_id}",
            )
            new = row.balance
    return EcoMutationResult(guild_id, user_id, old, new, amount)


# ============================================================
# 📊 Statistiques (/eco top)
# ============================================================

async def economy_stats(guild_id: int, *, present_ids: Optional[set[int]] = None) -> dict:
    """Chiffres du système pour /eco top.

    present_ids : membres encore sur le serveur (les comptes des membres
    partis sont déjà à 0, mais on ne compte que les présents par sécurité).
    """
    since = today_start_utc()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(EcoAccount.user_id, EcoAccount.balance)
                .where(EcoAccount.guild_id == guild_id, EcoAccount.balance > 0)
            )
        ).all()
        today = (
            await session.execute(
                select(EcoTransactionLog.type, func.coalesce(func.sum(EcoTransactionLog.amount), 0), func.count())
                .where(EcoTransactionLog.guild_id == guild_id, EcoTransactionLog.created_at >= since)
                .group_by(EcoTransactionLog.type)
            )
        ).all()
        activity = await session.get(EcoActivityTotal, (guild_id, today_paris()))

    balances = [b for uid, b in rows if present_ids is None or uid in present_ids]
    balances.sort()
    total = sum(balances)
    n = len(balances)
    median = 0
    if n:
        median = balances[n // 2] if n % 2 else (balances[n // 2 - 1] + balances[n // 2]) // 2
    richest = max(((uid, b) for uid, b in rows if present_ids is None or uid in present_ids),
                  key=lambda r: (r[1], -r[0]), default=None)

    by_type = {(t.value if hasattr(t, "value") else str(t)): (int(amount), int(count)) for t, amount, count in today}
    message_today = int(activity.message_amount) if activity else 0
    voice_today = int(activity.voice_amount) if activity else 0

    def amt(key: str) -> int:
        return by_type.get(key, (0, 0))[0]

    created_today = {
        "daily": amt("daily"),
        "admin_add": amt("admin_add"),
        "drop": amt("drop"),
        "messages": message_today,
        "voice": voice_today,
        "refund": amt("shop_refund"),
    }
    return {
        "circulation": total,
        "accounts": n,
        "average": (total // n) if n else 0,
        "median": median,
        "richest": richest,
        "created_today": created_today,
        "created_today_total": sum(created_today.values()),
        "removed_today": -amt("admin_remove"),
        "spent_today": -amt("shop_purchase"),
        "transfers_today": amt("transfer_in"),
        "dailies_today": by_type.get("daily", (0, 0))[1],
    }
