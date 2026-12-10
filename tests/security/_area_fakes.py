"""
Helpers for the cybedefend-audit proofs of the eco / giveaway / rappel area.

Only Discord and the database are replaced:
  - the database is a real SQLite file (SQLAlchemy + aiosqlite) in the test's
    temporary folder, with the repository's own models; get_session() keeps
    its own commit/rollback logic, only its engine changes;
  - Discord objects are unittest.mock objects carrying the attributes the code
    reads (id, roles, bot, guild, response/followup).
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("DISCORD_TOKEN", "test-discord-token")


async def use_sqlite(tmp_path, monkeypatch, tables):
    """Point utils.db.session.get_session() at a fresh SQLite file holding `tables`."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import utils.db.models  # noqa: F401  registers every model on Base.metadata
    from utils.db import session as session_module
    from utils.db.base import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'proof.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[t.__table__ for t in tables]))
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(session_module, "_async_session_factory", factory)
    _aware_datetimes_like_postgresql(Base)
    return engine


_AWARE_HOOKED = False


def _aware_datetimes_like_postgresql(Base) -> None:
    """PostgreSQL's timestamptz comes back timezone-aware (UTC); SQLite's comes back
    naive. Give ORM-loaded rows aware UTC datetimes, as production does."""
    global _AWARE_HOOKED
    if _AWARE_HOOKED:
        return
    from datetime import datetime, timezone

    from sqlalchemy import DateTime, event

    def _fix(target, *_args):
        for col in target.__table__.columns:
            if isinstance(col.type, DateTime) and col.type.timezone:
                value = target.__dict__.get(col.key)
                if isinstance(value, datetime) and value.tzinfo is None:
                    target.__dict__[col.key] = value.replace(tzinfo=timezone.utc)

    event.listen(Base, "load", _fix, propagate=True)
    event.listen(Base, "refresh", _fix, propagate=True)
    _AWARE_HOOKED = True


def fake_guild(guild_id: int = 111, owner_id: int = 1):
    guild = MagicMock(name="Guild")
    guild.id = guild_id
    guild.owner_id = owner_id
    guild.name = "Proof guild"
    guild.get_channel.return_value = None
    guild.get_role.return_value = None
    guild.me = None
    return guild


def fake_member(user_id: int, guild, *, roles=None):
    import discord

    member = MagicMock(spec=discord.Member, name=f"Member{user_id}")
    member.id = user_id
    member.bot = False
    member.guild = guild
    member.roles = roles or []
    member.display_name = f"user{user_id}"
    member.mention = f"<@{user_id}>"
    member.guild_permissions = discord.Permissions.none()
    member.joined_at = None
    member.created_at = None
    guild.get_member.side_effect = lambda uid: member if uid == user_id else None
    return member


def fake_interaction(user, guild, *, channel=None):
    inter = MagicMock(name="Interaction")
    inter.user = user
    inter.guild = guild
    inter.guild_id = guild.id
    inter.channel = channel
    inter.response = MagicMock()
    inter.response.defer = AsyncMock()
    inter.response.send_message = AsyncMock()
    inter.response.edit_message = AsyncMock()
    inter.response.is_done = MagicMock(return_value=True)
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock()
    inter.edit_original_response = AsyncMock()
    inter.message = MagicMock()
    inter.message.edit = AsyncMock()
    inter.client = None
    return inter


def texts_of(view) -> str:
    """Every TextDisplay content of a components-v2 view, joined."""
    from discord.ui import TextDisplay

    return "\n".join(c.content for c in view.walk_children() if isinstance(c, TextDisplay))


async def ban_from_bot(user_id: int) -> None:
    """Ban a user from GuideOn the way /dev ban does (bot_ban_manager.ban_user)."""
    from utils.managers.bot_ban_manager import ban_user

    await ban_user(user_id, "proof", moderator_id=999, duree_jours=30)


__all__ = ["use_sqlite", "fake_guild", "fake_member", "fake_interaction", "texts_of", "ban_from_bot", "SimpleNamespace"]
