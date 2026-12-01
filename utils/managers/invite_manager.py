"""
utils/managers/invite_manager.py — Système d'invite tracking.

Règles de comptage (révisées le 2026-12-01 suite à l'audit du système) :

- Total = regular + bonus - left. `fake` (compte de moins de 7 jours à
  l'arrivée) est purement informatif : il n'ajoute ni ne retire rien.
- Un membre ne rapporte qu'UN point à la fois (InviteLink.credited_inviter_id).
  Partir puis revenir, même via un autre lien, ne recrédite personne tant que
  le crédit précédent est en vigueur. Le crédit n'est annulé que par la
  pénalité "left" (départ moins de 24 h après le crédit) ou par une
  réinitialisation complète du classement du serveur.
- La fenêtre de pénalité se calcule depuis `credited_at` (et non plus
  `updated_at`, qui n'est pas rafraîchi quand un retour ne change aucune
  valeur).
- Verrou PAR SERVEUR (et non plus un verrou global partagé par tous les
  serveurs) : la clé primaire est déjà par serveur.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func, select, update

from utils.db.models.invite import (
    DEFAULT_ANNOUNCE_MESSAGE,
    DEFAULT_REWARD_THRESHOLD,
    InviteConfig,
    InviteLink,
    InviteStat,
)
from utils.db.session import get_session

log = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 60

VALID_TYPES = ("regular", "fake", "bonus", "left")

DEFAULT_CONFIG: dict = {
    "enabled": False,
    "reward_role_id": None,
    "reward_threshold": DEFAULT_REWARD_THRESHOLD,
    # Annonce permanente "qui a invité qui" à l'arrivée (Paul, 2026-09-28).
    "announce_active": False,
    "announce_channel_id": None,
    "announce_message": DEFAULT_ANNOUNCE_MESSAGE,
}

# Raisons renvoyées par record_join() quand une arrivée ne crédite personne.
SKIP_NO_INVITER = "no_inviter"          # vanity / externe / ambigu
SKIP_FAKE = "fake"                      # compte récent : informatif uniquement
SKIP_ALREADY_CREDITED = "already_credited"  # membre déjà compté (retour)
SKIP_NOT_ALLOWED = "not_allowed"        # crédit refusé par l'appelant (membre déjà reparti)

_config_cache: dict[int, tuple[dict, float]] = {}
_guild_locks: dict[int, asyncio.Lock] = {}


def _lock_for(guild_id: int) -> asyncio.Lock:
    """Verrou propre à un serveur (sérialise les écritures d'UN serveur)."""
    lock = _guild_locks.get(guild_id)
    if lock is None:
        lock = asyncio.Lock()
        _guild_locks[guild_id] = lock
    return lock


def forget_guild(guild_id: int) -> None:
    """Libère la mémoire associée à un serveur (cache config + verrou)."""
    _config_cache.pop(guild_id, None)
    lock = _guild_locks.get(guild_id)
    if lock is not None and not lock.locked():
        _guild_locks.pop(guild_id, None)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    """Aligne une datetime naïve sur UTC (SQLite / driver non tz-aware)."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _default_config() -> dict:
    return DEFAULT_CONFIG.copy()


def _empty_stats() -> dict:
    return {"regular": 0, "fake": 0, "bonus": 0, "left": 0, "total": 0}


# Expression SQL du total (identique à InviteStat.total).
_TOTAL_EXPR = InviteStat.regular + InviteStat.bonus - InviteStat.left


# ======================================================
# ===================== CONFIG =========================
# ======================================================

async def load_invite_config(guild_id: int) -> dict:
    """Charge la config invite d'un serveur."""
    now = time.monotonic()
    cached = _config_cache.get(guild_id)
    if cached is not None and (now - cached[1]) < CACHE_TTL_SECONDS:
        return cached[0].copy()

    async with get_session() as session:
        row = await session.get(InviteConfig, guild_id)
        cfg = row.to_dict() if row is not None else _default_config()

    _config_cache[guild_id] = (cfg, now)
    return cfg.copy()


async def save_invite_config(guild_id: int, partial: dict) -> dict:
    """Sauvegarde la config invite d'un serveur."""
    allowed = set(DEFAULT_CONFIG.keys())
    clean = {k: v for k, v in partial.items() if k in allowed}

    async with _lock_for(guild_id):
        async with get_session() as session:
            row = await session.get(InviteConfig, guild_id)
            if row is None:
                merged = {**_default_config(), **clean}
                row = InviteConfig(guild_id=guild_id, **merged)
                session.add(row)
            else:
                for k, v in clean.items():
                    setattr(row, k, v)
            await session.flush()
            result = row.to_dict()

        _config_cache[guild_id] = (result, time.monotonic())

    return result.copy()


async def reset_invite_config(guild_id: int) -> dict:
    """Remet la config aux valeurs par défaut."""
    return await save_invite_config(guild_id, _default_config())


async def delete_invite_config(guild_id: int) -> bool:
    """Supprime la config d'un serveur."""
    async with _lock_for(guild_id):
        async with get_session() as session:
            res = await session.execute(
                delete(InviteConfig).where(InviteConfig.guild_id == guild_id)
            )
            deleted = res.rowcount > 0
        _config_cache.pop(guild_id, None)
    return deleted


async def all_active_configs() -> list[dict]:
    """Configs dont enabled=True, avec guild_id inclus (pour les listeners)."""
    async with get_session() as session:
        rows = (
            await session.execute(
                select(InviteConfig).where(InviteConfig.enabled.is_(True))
            )
        ).scalars().all()

    out = []
    for r in rows:
        d = r.to_dict()
        d["guild_id"] = r.guild_id
        out.append(d)
    return out


# ======================================================
# ====================== STATS =========================
# ======================================================

async def get_user_stats(guild_id: int, user_id: int) -> dict:
    """Compteurs d'un membre."""
    async with get_session() as session:
        row = await session.get(InviteStat, (guild_id, user_id))
        return row.to_dict() if row is not None else _empty_stats()


async def _get_or_create_stat(session, guild_id: int, user_id: int) -> InviteStat:
    """Récupère la ligne stat."""
    row = await session.get(InviteStat, (guild_id, user_id))
    if row is None:
        row = InviteStat(guild_id=guild_id, user_id=user_id, regular=0, fake=0, bonus=0, left=0)
        session.add(row)
        await session.flush()
    return row


async def add_invite(guild_id: int, user_id: int, invite_type: str = "regular", amount: int = 1) -> dict:
    """Ajoute un nombre d'invitation au compteur d'un joueur."""
    if invite_type not in VALID_TYPES:
        raise ValueError(f"Type d'invite invalide : {invite_type!r}")
    if amount <= 0:
        return await get_user_stats(guild_id, user_id)

    async with _lock_for(guild_id):
        async with get_session() as session:
            row = await _get_or_create_stat(session, guild_id, user_id)
            current = getattr(row, invite_type)
            setattr(row, invite_type, max(0, current + amount))
            await session.flush()
            result = row.to_dict()
    return result


async def remove_invite(guild_id: int, user_id: int, invite_type: str = "regular", amount: int = 1) -> dict:
    """Retire un nombre d'invitation au compteur d'un joueur."""
    if invite_type not in VALID_TYPES:
        raise ValueError(f"Type d'invite invalide : {invite_type!r}")
    if amount <= 0:
        return await get_user_stats(guild_id, user_id)

    async with _lock_for(guild_id):
        async with get_session() as session:
            row = await _get_or_create_stat(session, guild_id, user_id)
            current = getattr(row, invite_type)
            setattr(row, invite_type, max(0, current - amount))
            await session.flush()
            result = row.to_dict()
    return result


async def reset_user_stats(guild_id: int, user_id: int) -> dict:
    """Réinitialise les compteurs d'invitation d'UN membre (pas du serveur
    entier : voir reset_guild_stats pour ça)."""
    async with _lock_for(guild_id):
        async with get_session() as session:
            row = await session.get(InviteStat, (guild_id, user_id))
            if row is not None:
                row.regular = row.fake = row.bonus = row.left = 0
                await session.flush()
    return _empty_stats()


async def reset_guild_stats(guild_id: int) -> dict:
    """Réinitialise TOUT le classement d'invitations d'un serveur.

    - supprime tous les compteurs (regular / fake / bonus / left) ;
    - annule tous les crédits "vivants" des liens (credited_inviter_id /
      credited_at) : le classement repart réellement de zéro, chaque membre
      pourra de nouveau rapporter un point à son prochain inviteur. On garde
      en revanche l'historique "qui a invité qui" (inviter_id, invite_code),
      affiché par /invite user.

    Renvoie {"stats_deleted": int, "links_reset": int}.
    """
    async with _lock_for(guild_id):
        async with get_session() as session:
            res_stats = await session.execute(
                delete(InviteStat).where(InviteStat.guild_id == guild_id)
            )
            res_links = await session.execute(
                update(InviteLink)
                .where(
                    InviteLink.guild_id == guild_id,
                    InviteLink.credited_inviter_id.isnot(None),
                )
                .values(credited_inviter_id=None, credited_at=None)
            )
    result = {
        "stats_deleted": res_stats.rowcount or 0,
        "links_reset": res_links.rowcount or 0,
    }
    log.info("[Invite] Reset complet du classement guild=%s %s", guild_id, result)
    return result


async def get_leaderboard(
    guild_id: int, limit: int = 10, offset: int = 0, *, only_positive: bool = True,
) -> list[tuple[int, dict]]:
    """Classement des membres du serveur, trié par total décroissant.

    Tri, filtrage et pagination faits en SQL (avant : toute la table du
    serveur était chargée puis triée en Python). Par défaut, seuls les
    membres au total strictement positif sont classés.
    """
    stmt = select(InviteStat).where(InviteStat.guild_id == guild_id)
    if only_positive:
        stmt = stmt.where(_TOTAL_EXPR > 0)
    stmt = stmt.order_by(_TOTAL_EXPR.desc(), InviteStat.regular.desc(), InviteStat.user_id.asc())
    if offset:
        stmt = stmt.offset(offset)
    if limit:
        stmt = stmt.limit(limit)

    async with get_session() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [(r.user_id, r.to_dict()) for r in rows]


async def count_ranked(guild_id: int, *, only_positive: bool = True) -> int:
    """Nombre de membres classés (gestion pagination), via COUNT en SQL."""
    stmt = select(func.count()).select_from(InviteStat).where(InviteStat.guild_id == guild_id)
    if only_positive:
        stmt = stmt.where(_TOTAL_EXPR > 0)
    async with get_session() as session:
        return (await session.execute(stmt)).scalar_one()


# ======================================================
# ====================== LINKS =========================
# ======================================================

async def record_join(
    guild_id: int,
    member_id: int,
    inviter_id: Optional[int],
    invite_code: Optional[str],
    is_fake: bool,
    *,
    allow_credit: bool = True,
) -> dict:
    """Gère l'arrivée d'un membre.

    Renvoie {"credited": bool, "skip_reason": str | None, "stats": dict}
    où `stats` sont les compteurs de l'inviteur après l'arrivée (compteurs
    vides si aucun inviteur).

    Le lien "qui a invité qui" est toujours mis à jour (affichage). Le point
    n'est crédité que si :
    - un inviteur est identifié ;
    - le compte n'est pas récent (sinon : `fake` +1, informatif) ;
    - le membre n'a pas déjà un crédit en vigueur (retour sur le serveur :
      faille n°1 de l'audit, farming par départs/retours) ;
    - l'appelant l'autorise (`allow_credit=False` quand le membre est déjà
      reparti pendant le traitement de son arrivée : faille n°2).
    """
    now = _utcnow()
    async with _lock_for(guild_id):
        async with get_session() as session:
            link = await session.get(InviteLink, (guild_id, member_id))
            if link is None:
                link = InviteLink(guild_id=guild_id, member_id=member_id)
                session.add(link)
            link.inviter_id = inviter_id
            link.invite_code = invite_code
            link.is_fake = is_fake
            link.counted_left = False
            # Toujours poser la date explicitement : sans changement de
            # valeur, SQLAlchemy n'émet aucun UPDATE et onupdate ne joue pas.
            link.updated_at = now

            credited = False
            skip_reason: Optional[str] = None
            stats = _empty_stats()

            if inviter_id is None:
                skip_reason = SKIP_NO_INVITER
            elif not allow_credit:
                skip_reason = SKIP_NOT_ALLOWED
            elif link.credited_inviter_id is not None:
                skip_reason = SKIP_ALREADY_CREDITED
            elif is_fake:
                skip_reason = SKIP_FAKE
            else:
                credited = True

            if inviter_id is not None:
                stat = await _get_or_create_stat(session, guild_id, inviter_id)
                if credited:
                    stat.regular += 1
                    link.credited_inviter_id = inviter_id
                    link.credited_at = now
                elif skip_reason == SKIP_FAKE:
                    stat.fake += 1
                await session.flush()
                stats = stat.to_dict()
            else:
                await session.flush()

    return {"credited": credited, "skip_reason": skip_reason, "stats": stats}


async def mark_left(
    guild_id: int, member_id: int, *, penalty_window: timedelta,
) -> Optional[tuple[int, dict]]:
    """Gère le départ d'un membre.

    Pénalise ("left" +1) l'inviteur qui détient le crédit en vigueur de ce
    membre, uniquement si le départ survient moins de `penalty_window` après
    la date du crédit. Le crédit est alors annulé : le membre pourra de
    nouveau rapporter un point s'il revient. Au-delà de la fenêtre, le
    crédit reste acquis (règle V3) et un retour ne recréditera personne.

    Renvoie (inviter_id, stats) si une pénalité a été appliquée, sinon None.
    """
    async with _lock_for(guild_id):
        async with get_session() as session:
            link = await session.get(InviteLink, (guild_id, member_id))
            if link is None or link.counted_left:
                return None
            inviter_id = link.credited_inviter_id
            credited_at = _aware(link.credited_at)
            if inviter_id is None or credited_at is None:
                return None
            if _utcnow() - credited_at >= penalty_window:
                return None

            link.counted_left = True
            link.credited_inviter_id = None
            link.credited_at = None

            stat = await _get_or_create_stat(session, guild_id, inviter_id)
            stat.left += 1
            await session.flush()
            result = stat.to_dict()
    return (inviter_id, result)


async def get_link(guild_id: int, member_id: int) -> Optional[dict]:
    """Renvoie le lien d'invitation d'un membre."""
    async with get_session() as session:
        row = await session.get(InviteLink, (guild_id, member_id))
        return row.to_dict() if row is not None else None
