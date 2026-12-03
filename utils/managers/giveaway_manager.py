"""
utils/managers/giveaway_manager.py — Système de giveaway (accès base).

2026-12-01 (audit giveaway) :
- plus de verrou global partagé par tous les serveurs : verrou par giveaway
  pour les écritures de métadonnées, verrou par serveur pour la blacklist,
  et l'unicité d'une participation repose sur la clé primaire ;
- `claim_end()` : passage atomique "en cours" → "terminé" (une seule
  clôture possible, même si la boucle automatique et "Terminer maintenant"
  tombent en même temps) ;
- historique des tirages (`winners_history`), purge des giveaways orphelins,
  comptages en SQL.

La logique métier (éligibilité, tirage, annonces) vit dans
utils/giveaway_logic.py.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from utils.db.models.giveaway import (
    ENTRY_MODE_BUTTON,
    GIVEAWAY_ID_LENGTH,
    Giveaway,
    GiveawayBlacklist,
    GiveawayParticipant,
)

from utils.db.session import get_session

log = logging.getLogger(__name__)

ALLOWED_UPDATE_FIELDS = {
    "channel_id", "message_id", "prize", "winners_count", "end_time",
    "ended", "winners", "requirements", "bonus_entries",
}

ALLOWED_REQUIREMENT_KEYS = {
    "role_id",              # rôle requis
    "min_invites",          # invitations minimum
    "min_server_age_days",  # ancienneté serveur en jours
    "forbidden_role_id",    # rôle interdit
    "min_account_age_days", # âge minimum du compte Discord (2026-12-01)
}

MAX_BONUS_ROLES = 5
MAX_BONUS_EXTRA = 10

# Nombre maximum de gagnants par giveaway (Paul, 2026-12-01).
MAX_WINNERS_STANDARD = 15
MAX_WINNERS_GOLD = 25

_gid_locks: dict[str, asyncio.Lock] = {}
_guild_locks: dict[int, asyncio.Lock] = {}


def _lock_gid(giveaway_id: str) -> asyncio.Lock:
    lock = _gid_locks.get(giveaway_id)
    if lock is None:
        lock = asyncio.Lock()
        _gid_locks[giveaway_id] = lock
    return lock


def _lock_guild(guild_id: int) -> asyncio.Lock:
    lock = _guild_locks.get(guild_id)
    if lock is None:
        lock = asyncio.Lock()
        _guild_locks[guild_id] = lock
    return lock


# ======================================================
# ============== HELPERS / INTERNES ===============
# ======================================================

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: Optional[datetime]) -> Optional[datetime]:
    """Normalise une datetime."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _giveaway_to_dict(g: Giveaway) -> dict:
    """Convertit un objet en dict."""
    d = g.to_dict()
    d["end_time"] = _ensure_aware(d["end_time"])
    d["created_at"] = _ensure_aware(d.get("created_at"))
    return d


def _blacklist_to_dict(bl: GiveawayBlacklist) -> dict:
    """Convertit un objet en dict."""
    d = bl.to_dict()
    d["expires_at"] = _ensure_aware(d["expires_at"])
    d["created_at"] = _ensure_aware(d["created_at"])
    return d


def _sanitize_requirements(req: Optional[dict]) -> dict:
    """Filtre les clés de requirements."""
    if not req:
        return {}
    return {k: v for k, v in req.items() if k in ALLOWED_REQUIREMENT_KEYS}


def max_winners(guild_id: int) -> int:
    """Nombre maximum de gagnants autorisé pour ce serveur : 15, ou 25 pour
    un serveur Gold+."""
    try:
        from utils.managers.boutique_manager import is_gold_id
        gold = bool(is_gold_id(guild_id))
    except Exception:
        gold = False
    return MAX_WINNERS_GOLD if gold else MAX_WINNERS_STANDARD


def winners_limit_message(guild_id: int) -> str:
    """Message d'erreur quand le nombre de gagnants dépasse la limite."""
    limit = max_winners(guild_id)
    if limit >= MAX_WINNERS_GOLD:
        return f"Maximum **{limit}** gagnants par giveaway."
    return f"Maximum **{limit}** gagnants par giveaway (**{MAX_WINNERS_GOLD}** avec Gold+)."


def sanitize_bonus_entries(entries: Optional[list]) -> list[dict]:
    """Normalise les participations bonus : [{"role_id": int, "extra": int}],
    un rôle au plus une fois, `extra` borné à 1..MAX_BONUS_EXTRA, au plus
    MAX_BONUS_ROLES rôles."""
    out: list[dict] = []
    seen: set[int] = set()
    for e in entries or []:
        try:
            role_id = int(e["role_id"])
            extra = int(e["extra"])
        except (KeyError, TypeError, ValueError):
            continue
        if role_id in seen or extra < 1:
            continue
        seen.add(role_id)
        out.append({"role_id": role_id, "extra": min(extra, MAX_BONUS_EXTRA)})
        if len(out) >= MAX_BONUS_ROLES:
            break
    return out


# ======================================================
# =================== GIVEAWAYS ========================
# ======================================================

async def _generate_unique_id(session) -> str:
    """Génère ID de giveaway unique."""
    for _ in range(10):
        candidate = secrets.token_hex(GIVEAWAY_ID_LENGTH // 2).upper()
        existing = await session.get(Giveaway, candidate)
        if existing is None:
            return candidate

    raise RuntimeError("Impossible de générer un giveaway_id unique")


async def create_giveaway(
    *, guild_id: int, channel_id: int, host_id: int, prize: str, winners_count: int,
    duration_seconds: int, requirements: Optional[dict] = None,
    bonus_entries: Optional[list] = None, entry_mode: str = ENTRY_MODE_BUTTON,
) -> str:
    """Crée un giveaway."""

    if winners_count < 1:
        raise ValueError("winners_count doit être >= 1")
    if winners_count > max_winners(guild_id):
        raise ValueError(
            f"Maximum {max_winners(guild_id)} gagnants par giveaway"
            + ("" if max_winners(guild_id) >= MAX_WINNERS_GOLD else f" ({MAX_WINNERS_GOLD} avec Gold+)")
            + "."
        )
    if duration_seconds <= 0:
        raise ValueError("duration_seconds doit être > 0")
    if not prize or not prize.strip():
        raise ValueError("prize ne peut pas être vide")

    end_time = _utcnow() + timedelta(seconds=duration_seconds)
    clean_req = _sanitize_requirements(requirements)

    async with get_session() as session:
        gid = await _generate_unique_id(session)
        g = Giveaway(
            id=gid,
            guild_id=guild_id,
            channel_id=channel_id,
            message_id=None,
            host_id=host_id,
            prize=prize.strip(),
            winners_count=winners_count,
            end_time=end_time,
            ended=False,
            winners=[],
            requirements=clean_req,
            entry_mode=entry_mode,
            bonus_entries=sanitize_bonus_entries(bonus_entries),
            winners_history=[],
        )
        session.add(g)
        await session.flush()
    return gid


async def get_giveaway(giveaway_id: str) -> Optional[dict]:
    """Récupère un giveaway par son ID."""
    async with get_session() as session:
        g = await session.get(Giveaway, giveaway_id)
        return _giveaway_to_dict(g) if g is not None else None


async def get_giveaway_by_message(guild_id: int, message_id: int) -> Optional[dict]:
    """Récupère un giveaway à partir du message ID."""

    async with get_session() as session:
        rows = (
            await session.execute(
                select(Giveaway).where(
                    Giveaway.guild_id == guild_id,
                    Giveaway.message_id == message_id,
                )
            )
        ).scalars().all()
    if not rows:
        return None
    return _giveaway_to_dict(rows[0])


async def update_giveaway(giveaway_id: str, **updates) -> Optional[dict]:
    """Mise à jour d'un giveaway."""

    clean = {k: v for k, v in updates.items() if k in ALLOWED_UPDATE_FIELDS}
    if "requirements" in clean:
        clean["requirements"] = _sanitize_requirements(clean["requirements"])
    if "bonus_entries" in clean:
        clean["bonus_entries"] = sanitize_bonus_entries(clean["bonus_entries"])
    if not clean:
        return await get_giveaway(giveaway_id)

    async with _lock_gid(giveaway_id):
        async with get_session() as session:
            g = await session.get(Giveaway, giveaway_id)
            if g is None:
                return None
            if "winners_count" in clean and not 1 <= int(clean["winners_count"]) <= max_winners(g.guild_id):
                raise ValueError(f"winners_count hors limite (1 à {max_winners(g.guild_id)})")
            for k, v in clean.items():
                setattr(g, k, v)
            await session.flush()
            return _giveaway_to_dict(g)


async def set_message_id(giveaway_id: str, message_id: int) -> bool:
    """Enregistre le message_id après envoi du panel."""
    result = await update_giveaway(giveaway_id, message_id=message_id)
    return result is not None


async def claim_end(giveaway_id: str) -> bool:
    """Passe le giveaway à "terminé" SEULEMENT s'il est encore en cours.

    Une seule requête (UPDATE ... WHERE ended = false) : si deux clôtures
    arrivent en même temps (boucle automatique + "Terminer maintenant"),
    une seule obtient True et fait le tirage. Avant, les deux tiraient au
    sort et l'annonce publique pouvait contredire la base (audit n°2).
    """
    async with get_session() as session:
        res = await session.execute(
            update(Giveaway)
            .where(Giveaway.id == giveaway_id, Giveaway.ended.is_(False))
            .values(ended=True)
        )
        return (res.rowcount or 0) == 1


async def release_end(giveaway_id: str) -> None:
    """Annule un claim_end() quand la clôture a échoué AVANT l'enregistrement
    des gagnants : le giveaway repasse « en cours » et la boucle de clôture
    réessaiera au passage suivant (sinon il restait terminé sans gagnant)."""
    async with get_session() as session:
        await session.execute(
            update(Giveaway).where(Giveaway.id == giveaway_id).values(ended=False)
        )


async def record_draw(giveaway_id: str, winners: list[int], entry: dict) -> Optional[dict]:
    """Enregistre la liste des gagnants ET ajoute une entrée à l'historique."""
    entry = {"at": _utcnow().isoformat(), **entry}
    async with _lock_gid(giveaway_id):
        async with get_session() as session:
            g = await session.get(Giveaway, giveaway_id)
            if g is None:
                return None
            g.winners = list(winners)
            g.winners_history = list(g.winners_history or []) + [entry]
            await session.flush()
            return _giveaway_to_dict(g)


async def end_giveaway(giveaway_id: str, winners: list[int]) -> Optional[dict]:
    """Compatibilité : marque terminé avec une liste de gagnants (sans
    passer par claim_end). Préférer utils.giveaway_logic.close_giveaway()."""
    return await update_giveaway(giveaway_id, ended=True, winners=list(winners))


async def delete_giveaway(giveaway_id: str) -> bool:
    """Supprime un giveaway."""

    async with _lock_gid(giveaway_id):
        async with get_session() as session:
            res = await session.execute(
                delete(Giveaway).where(Giveaway.id == giveaway_id)
            )
            deleted = res.rowcount > 0
            if deleted:
                await session.execute(
                    delete(GiveawayParticipant).where(
                        GiveawayParticipant.giveaway_id == giveaway_id
                    )
                )
    _gid_locks.pop(giveaway_id, None)
    return deleted


async def get_active_giveaways(guild_id: int) -> list[dict]:
    """Récupère les giveaways en cours."""

    async with get_session() as session:
        rows = (
            await session.execute(
                select(Giveaway).where(
                    Giveaway.guild_id == guild_id,
                    Giveaway.ended.is_(False),
                    Giveaway.message_id.isnot(None),
                ).order_by(Giveaway.end_time.asc())
            )
        ).scalars().all()
    return [_giveaway_to_dict(g) for g in rows]


async def get_ended_giveaways(guild_id: int, limit: int = 10) -> list[dict]:
    """Récupère les giveaways terminés."""

    async with get_session() as session:
        rows = (
            await session.execute(
                select(Giveaway).where(
                    Giveaway.guild_id == guild_id,
                    Giveaway.ended.is_(True),
                ).order_by(Giveaway.end_time.desc()).limit(limit)
            )
        ).scalars().all()
    return [_giveaway_to_dict(g) for g in rows]


async def get_all_expired_giveaways() -> list[dict]:
    """Récupère tous les giveaways expirés (index ix_giveaways_ended_end_time)."""

    now = _utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Giveaway).where(
                    Giveaway.ended.is_(False),
                    Giveaway.end_time <= now,
                    Giveaway.message_id.isnot(None),
                )
            )
        ).scalars().all()
    return [_giveaway_to_dict(g) for g in rows]


async def purge_orphan_giveaways(older_than: timedelta) -> int:
    """Supprime les giveaways jamais publiés (message_id NULL) depuis plus de
    `older_than` : crash ou échec entre la création en base et l'envoi du
    panneau (audit n°11). Invisibles partout et jamais clôturés sinon."""
    cutoff = _utcnow() - older_than
    async with get_session() as session:
        ids = (
            await session.execute(
                select(Giveaway.id).where(
                    Giveaway.message_id.is_(None),
                    Giveaway.created_at <= cutoff,
                )
            )
        ).scalars().all()
        if not ids:
            return 0
        await session.execute(delete(GiveawayParticipant).where(GiveawayParticipant.giveaway_id.in_(ids)))
        await session.execute(delete(Giveaway).where(Giveaway.id.in_(ids)))
    return len(ids)


# ======================================================
# ================== PARTICIPANTS ======================
# ======================================================

async def add_participant(giveaway_id: str, user_id: int) -> bool:
    """Ajoute un participant. False s'il participait déjà.

    Pas de verrou : l'unicité est garantie par la clé primaire
    (giveaway_id, user_id) ; un doublon concurrent lève IntegrityError.
    """
    try:
        async with get_session() as session:
            existing = await session.get(GiveawayParticipant, (giveaway_id, user_id))
            if existing is not None:
                return False
            session.add(GiveawayParticipant(giveaway_id=giveaway_id, user_id=user_id))
            await session.flush()
    except IntegrityError:
        return False
    return True


async def remove_participant(giveaway_id: str, user_id: int) -> bool:
    """Retire un participant."""
    async with get_session() as session:
        res = await session.execute(
            delete(GiveawayParticipant).where(
                GiveawayParticipant.giveaway_id == giveaway_id,
                GiveawayParticipant.user_id == user_id,
            )
        )
        return res.rowcount > 0


async def set_participants(giveaway_id: str, user_ids: set[int]) -> tuple[int, int]:
    """Aligne la liste des participants sur `user_ids` (réconciliation des
    anciens giveaways à réaction). Renvoie (ajoutés, retirés)."""
    current = set(await get_participants(giveaway_id))
    to_add = set(user_ids) - current
    to_remove = current - set(user_ids)
    async with get_session() as session:
        if to_remove:
            await session.execute(
                delete(GiveawayParticipant).where(
                    GiveawayParticipant.giveaway_id == giveaway_id,
                    GiveawayParticipant.user_id.in_(to_remove),
                )
            )
        for uid in to_add:
            session.add(GiveawayParticipant(giveaway_id=giveaway_id, user_id=uid))
    return len(to_add), len(to_remove)


async def remove_user_from_active_giveaways(guild_id: int, user_id: int) -> list[str]:
    """Retire un membre de tous les giveaways EN COURS d'un serveur (utilisé
    quand il est blacklisté). Renvoie les IDs des giveaways concernés."""
    async with get_session() as session:
        active_ids = (
            await session.execute(
                select(Giveaway.id).where(Giveaway.guild_id == guild_id, Giveaway.ended.is_(False))
            )
        ).scalars().all()
        if not active_ids:
            return []
        affected = (
            await session.execute(
                select(GiveawayParticipant.giveaway_id).where(
                    GiveawayParticipant.user_id == user_id,
                    GiveawayParticipant.giveaway_id.in_(active_ids),
                )
            )
        ).scalars().all()
        if affected:
            await session.execute(
                delete(GiveawayParticipant).where(
                    GiveawayParticipant.user_id == user_id,
                    GiveawayParticipant.giveaway_id.in_(affected),
                )
            )
    return list(affected)


async def get_participants(giveaway_id: str) -> list[int]:
    """Liste des user_ids participants, dans l'ordre d'arrivée."""
    async with get_session() as session:
        rows = (
            await session.execute(
                select(GiveawayParticipant.user_id).where(
                    GiveawayParticipant.giveaway_id == giveaway_id
                ).order_by(GiveawayParticipant.created_at.asc())
            )
        ).all()
    return [r[0] for r in rows]


async def count_participants(giveaway_id: str) -> int:
    """Comptage rapide via COUNT."""
    async with get_session() as session:
        result = await session.execute(
            select(func.count()).select_from(GiveawayParticipant).where(
                GiveawayParticipant.giveaway_id == giveaway_id
            )
        )
        return result.scalar_one()


async def is_participant(giveaway_id: str, user_id: int) -> bool:
    """Vérifie si un user participe."""
    async with get_session() as session:
        row = await session.get(GiveawayParticipant, (giveaway_id, user_id))
        return row is not None


# ======================================================
# ==================== BLACKLIST =======================
# ======================================================

async def add_to_blacklist(guild_id: int, user_id: int, added_by: int, reason: Optional[str] = None, expires_at: Optional[datetime] = None,) -> dict:
    """Gestion du système de blacklist giveaway."""

    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if reason is not None:
        reason = reason.strip() or None

    async with _lock_guild(guild_id):
        async with get_session() as session:
            row = await session.get(GiveawayBlacklist, (guild_id, user_id))
            if row is None:
                row = GiveawayBlacklist(
                    guild_id=guild_id,
                    user_id=user_id,
                    added_by=added_by,
                    reason=reason,
                    expires_at=expires_at,
                )
                session.add(row)
            else:
                row.added_by = added_by
                row.reason = reason
                row.expires_at = expires_at
            await session.flush()
            return _blacklist_to_dict(row)


async def remove_from_blacklist(guild_id: int, user_id: int) -> bool:
    """Retire un utilisateur de la blacklist."""
    async with _lock_guild(guild_id):
        async with get_session() as session:
            res = await session.execute(
                delete(GiveawayBlacklist).where(
                    GiveawayBlacklist.guild_id == guild_id,
                    GiveawayBlacklist.user_id == user_id,
                )
            )
            return res.rowcount > 0


async def is_blacklisted(guild_id: int, user_id: int) -> bool:
    """Retourne True si l'utilisateur est blacklist"""
    async with get_session() as session:
        row = await session.get(GiveawayBlacklist, (guild_id, user_id))
        if row is None:
            return False
        exp = _ensure_aware(row.expires_at)
        if exp is None:
            return True
        return _utcnow() < exp


async def get_blacklisted_ids(guild_id: int) -> set[int]:
    """Ensemble des membres actuellement blacklistés (une seule requête,
    utilisé au tirage pour revérifier tous les candidats)."""
    now = _utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(GiveawayBlacklist.user_id, GiveawayBlacklist.expires_at)
                .where(GiveawayBlacklist.guild_id == guild_id)
            )
        ).all()
    return {uid for uid, exp in rows if exp is None or now < _ensure_aware(exp)}


async def get_blacklist(guild_id: int, include_expired: bool = False) -> list[dict]:
    """Renvoie la liste des utilisateurs blacklisté sur un serveur."""

    async with get_session() as session:
        rows = (
            await session.execute(
                select(GiveawayBlacklist).where(
                    GiveawayBlacklist.guild_id == guild_id
                ).order_by(GiveawayBlacklist.created_at.desc())
            )
        ).scalars().all()

    out: list[dict] = []
    now = _utcnow()
    for r in rows:
        d = _blacklist_to_dict(r)
        if not include_expired:
            exp = d["expires_at"]
            if exp is not None and exp <= now:
                continue
        out.append(d)
    return out


async def count_blacklist(guild_id: int, include_expired: bool = False) -> int:
    """Nombre d'utilisateur blacklist (COUNT en SQL)."""
    stmt = select(func.count()).select_from(GiveawayBlacklist).where(GiveawayBlacklist.guild_id == guild_id)
    if not include_expired:
        stmt = stmt.where(
            (GiveawayBlacklist.expires_at.is_(None)) | (GiveawayBlacklist.expires_at > _utcnow())
        )
    async with get_session() as session:
        return (await session.execute(stmt)).scalar_one()


async def purge_expired_blacklist(guild_id: Optional[int] = None) -> int:
    """Nettoie les données de blacklist expirées."""

    now = _utcnow()
    async with get_session() as session:
        stmt = delete(GiveawayBlacklist).where(
            GiveawayBlacklist.expires_at.isnot(None),
            GiveawayBlacklist.expires_at <= now,
        )
        if guild_id is not None:
            stmt = stmt.where(GiveawayBlacklist.guild_id == guild_id)
        res = await session.execute(stmt)
        return res.rowcount
