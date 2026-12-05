"""
utils/managers/eco_drop_manager.py — Drops (/eco drop).

Un drop = un message public avec un bouton « Récupérer ». Récompense :
argent, un article de /eco articles, des invitations bonus (système
d'invitations) ou de l'EXP (système d'EXP). Le premier qui clique gagne,
ou les N premiers si le drop a plusieurs gagnants ; il expire après la
durée choisie.

La récupération est sûre même si deux membres cliquent en même temps :
verrou par drop dans le processus + contrainte d'unicité (drop, membre)
en base + comptage des gagnants dans la même transaction.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select

from utils.db.models.eco import EcoDrop, EcoDropClaim
from utils.db.session import get_session

REWARD_TYPES = ("money", "item", "invites", "exp")
MAX_WINNERS = 20
MIN_DURATION_MINUTES = 1
MAX_DURATION_MINUTES = 24 * 60
MAX_OPEN_DROPS = 5           # drops ouverts en même temps par serveur
MAX_MONEY = 1_000_000_000
MAX_INVITES = 100
MAX_EXP = 1_000_000

CLAIM_OK = "ok"
CLAIM_ALREADY = "already"
CLAIM_FULL = "full"
CLAIM_ENDED = "ended"
CLAIM_MISSING = "missing"

_locks: dict[int, asyncio.Lock] = {}


def _lock(drop_id: int) -> asyncio.Lock:
    lock = _locks.get(drop_id)
    if lock is None:
        lock = _locks[drop_id] = asyncio.Lock()
    return lock


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _dict(row: EcoDrop) -> dict:
    d = row.to_dict()
    d["expires_at"] = _aware(d["expires_at"])
    d["ended_at"] = _aware(d["ended_at"])
    return d


async def count_open(guild_id: int) -> int:
    now = _utcnow()
    async with get_session() as session:
        return (
            await session.execute(
                select(func.count()).select_from(EcoDrop)
                .where(EcoDrop.guild_id == guild_id, EcoDrop.ended_at.is_(None), EcoDrop.expires_at > now)
            )
        ).scalar_one()


async def create_drop(
    guild_id: int, channel_id: int, created_by: int, *, reward_type: str, amount: Optional[int] = None,
    item: Optional[dict] = None, winners_max: int = 1, duration_minutes: int = 10,
) -> dict:
    if reward_type not in REWARD_TYPES:
        raise ValueError(f"reward_type inconnu : {reward_type!r}")
    winners_max = max(1, min(MAX_WINNERS, int(winners_max)))
    duration_minutes = max(MIN_DURATION_MINUTES, min(MAX_DURATION_MINUTES, int(duration_minutes)))
    async with get_session() as session:
        row = EcoDrop(
            guild_id=guild_id, channel_id=channel_id, created_by=created_by, reward_type=reward_type,
            amount=amount if reward_type != "item" else None,
            item_id=item["id"] if item else None,
            item_name=item["name"] if item else None,
            item_emoji=item.get("emoji") if item else None,
            winners_max=winners_max,
            expires_at=_utcnow() + timedelta(minutes=duration_minutes),
        )
        session.add(row)
        await session.flush()
        return _dict(row)


async def set_message(drop_id: int, message_id: int) -> None:
    async with get_session() as session:
        row = await session.get(EcoDrop, drop_id)
        if row is not None:
            row.message_id = message_id


async def get_drop(drop_id: int) -> Optional[dict]:
    async with get_session() as session:
        row = await session.get(EcoDrop, drop_id)
        return _dict(row) if row is not None else None


async def list_claims(drop_id: int) -> list[int]:
    async with get_session() as session:
        return list(
            (
                await session.execute(
                    select(EcoDropClaim.user_id).where(EcoDropClaim.drop_id == drop_id)
                    .order_by(EcoDropClaim.id.asc())
                )
            ).scalars().all()
        )


async def claim(drop_id: int, user_id: int) -> tuple[str, Optional[dict], int]:
    """Réserve une place de gagnant. (statut, drop, nombre de gagnants après coup).

    Le drop se ferme (« claimed ») quand le dernier gagnant a récupéré.
    """
    async with _lock(drop_id):
        async with get_session() as session:
            row = (
                await session.execute(
                    select(EcoDrop).where(EcoDrop.id == drop_id).with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if row is None:
                return CLAIM_MISSING, None, 0
            count = (
                await session.execute(
                    select(func.count()).select_from(EcoDropClaim).where(EcoDropClaim.drop_id == drop_id)
                )
            ).scalar_one()
            already = (
                await session.execute(
                    select(EcoDropClaim.id).where(EcoDropClaim.drop_id == drop_id, EcoDropClaim.user_id == user_id)
                )
            ).first()
            if already is not None:
                return CLAIM_ALREADY, _dict(row), count
            if row.ended_at is not None or _aware(row.expires_at) <= _utcnow():
                return (CLAIM_FULL if row.end_reason == "claimed" else CLAIM_ENDED), _dict(row), count
            if count >= row.winners_max:
                return CLAIM_FULL, _dict(row), count
            session.add(EcoDropClaim(drop_id=drop_id, user_id=user_id))
            count += 1
            if count >= row.winners_max:
                row.ended_at, row.end_reason = _utcnow(), "claimed"
            await session.flush()
            return CLAIM_OK, _dict(row), count


async def unclaim(drop_id: int, user_id: int) -> None:
    """Annule une récupération (récompense impossible à donner) : la place se libère."""
    async with _lock(drop_id):
        async with get_session() as session:
            claim_row = (
                await session.execute(
                    select(EcoDropClaim).where(EcoDropClaim.drop_id == drop_id, EcoDropClaim.user_id == user_id)
                )
            ).scalar_one_or_none()
            if claim_row is not None:
                await session.delete(claim_row)
            row = await session.get(EcoDrop, drop_id)
            if row is not None and row.end_reason == "claimed" and _aware(row.expires_at) > _utcnow():
                row.ended_at, row.end_reason = None, None


async def end_drop(drop_id: int, reason: str) -> bool:
    """Termine un drop encore ouvert. True si c'est cet appel qui l'a terminé."""
    async with _lock(drop_id):
        async with get_session() as session:
            row = await session.get(EcoDrop, drop_id)
            if row is None or row.ended_at is not None:
                return False
            row.ended_at, row.end_reason = _utcnow(), reason
            return True


async def due_drops(limit: int = 50) -> list[dict]:
    """Drops ouverts dont le délai est dépassé."""
    now = _utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(EcoDrop).where(EcoDrop.ended_at.is_(None), EcoDrop.expires_at <= now)
                .order_by(EcoDrop.expires_at.asc()).limit(limit)
            )
        ).scalars().all()
    return [_dict(r) for r in rows]
