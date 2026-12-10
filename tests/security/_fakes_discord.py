"""
Fakes Discord partagés par les preuves cybedefend-audit (tests/security).

Ils ne remplacent que Discord : rôles avec une position et des comparaisons
comme discord.Role, membres qui passent isinstance(x, discord.Member),
interactions qui enregistrent ce que le code répond.
"""

from __future__ import annotations

import os
from functools import total_ordering
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("DISCORD_TOKEN", "test-discord-token")

import discord  # noqa: E402


@total_ordering
class FakeRole:
    """Rôle Discord : comparé par position, comme discord.Role."""

    def __init__(self, role_id: int, position: int, *, default: bool = False, name: str | None = None):
        self.id = role_id
        self.position = position
        self._default = default
        self.name = name or f"role-{role_id}"
        self.mention = f"<@&{role_id}>"
        self.managed = False
        self.permissions = discord.Permissions.none()

    def __eq__(self, other):
        return isinstance(other, FakeRole) and other.id == self.id

    def __hash__(self):
        return hash(self.id)

    def __lt__(self, other):
        return self.position < other.position

    def is_default(self):
        return self._default

    def is_bot_managed(self):
        return False

    def is_integration(self):
        return False

    def is_premium_subscriber(self):
        return False


def make_member(member_id: int, *, guild, top_role: FakeRole, administrator: bool = False,
                roles: list[FakeRole] | None = None, bot: bool = False):
    member = MagicMock(spec=discord.Member)
    member.id = member_id
    member.bot = bot
    member.guild = guild
    member.top_role = top_role
    member.roles = roles if roles is not None else [top_role]
    member.guild_permissions = discord.Permissions(administrator=administrator)
    member.mention = f"<@{member_id}>"
    member.display_name = f"member-{member_id}"
    member.name = f"member-{member_id}"
    member.__str__ = lambda self: f"member-{member_id}"
    member.send = AsyncMock()
    member.add_roles = AsyncMock()
    return member


def make_guild(guild_id: int, *, owner_id: int, bot_top_position: int = 50):
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.owner_id = owner_id
    guild.name = f"guild-{guild_id}"
    me = MagicMock(spec=discord.Member)
    me.id = 999
    me.top_role = FakeRole(9990, bot_top_position)
    me.guild_permissions = discord.Permissions(manage_roles=True, ban_members=True, kick_members=True)
    guild.me = me
    guild.default_role = FakeRole(guild_id, 0, default=True)
    guild._members = {}
    guild._roles = {}
    guild.get_member = lambda mid: guild._members.get(mid)
    guild.get_role = lambda rid: guild._roles.get(rid)
    guild.ban = AsyncMock()
    guild.unban = AsyncMock()
    guild.kick = AsyncMock()
    return guild


class FakeResponse:
    def __init__(self, recorder: "FakeInteraction"):
        self._done = False
        self._rec = recorder

    def is_done(self):
        return self._done

    async def defer(self, *args, **kwargs):
        self._done = True

    async def send_message(self, *args, **kwargs):
        self._done = True
        self._rec.sent.append(kwargs)

    async def edit_message(self, *args, **kwargs):
        self._done = True
        self._rec.edits.append(kwargs)

    async def send_modal(self, modal):
        self._done = True
        self._rec.modals.append(modal)


class FakeFollowup:
    def __init__(self, recorder: "FakeInteraction"):
        self._rec = recorder

    async def send(self, *args, **kwargs):
        self._rec.sent.append(kwargs)


class FakeInteraction:
    """Interaction : Discord garantit user, guild et guild_id ; tout le reste est enregistré."""

    def __init__(self, *, user, guild, channel=None, message=None):
        self.user = user
        self.guild = guild
        self.guild_id = guild.id
        self.channel = channel
        self.channel_id = getattr(channel, "id", None)
        self.message = message
        self.client = MagicMock()
        self.data = {}
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.modals: list = []
        self.response = FakeResponse(self)
        self.followup = FakeFollowup(self)

    async def edit_original_response(self, *args, **kwargs):
        self.edits.append(kwargs)


def find_buttons(view, label: str):
    return [item for item in view.walk_children()
            if isinstance(item, discord.ui.Button) and item.label == label]
