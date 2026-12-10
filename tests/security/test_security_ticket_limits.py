"""
Proof (cybedefend-audit): the per-member ticket limit is checked when the
"Ouvrir un ticket" button is clicked, never when the modal is submitted.

views/ticket/panel_public_view.py: OpenTicketButton.callback counts the member's
open tickets and shows CreateTicketModal; CreateTicketModal.on_submit creates the
channel without counting again. A member clicks the button, waits out the 30 s
cooldown, clicks again (still 0 tickets), then submits both modals: two tickets,
where MAX_TICKETS_USER_DEFAULT is 1. Repeated, it also passes the per-panel cap.

Raw run:
    python -m pytest -p no:cacheprovider --runxfail -q tests/security/test_security_ticket_limits.py
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from _fakes_discord import FakeInteraction, FakeRole, make_guild, make_member

GUILD_ID = 1111
OWNER_ID = 10
PANEL_ID = "P1"
CATEGORY_ID = 7000


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/usage-limit-not-enforced")
async def test_security_member_cannot_open_more_tickets_than_the_limit(monkeypatch):
    import views.ticket.panel_public_view as ppv
    from utils.ticket_limits import MAX_TICKETS_USER_DEFAULT

    guild = make_guild(GUILD_ID, owner_id=OWNER_ID)
    member = make_member(20, guild=guild, top_role=FakeRole(1, 1))
    guild._members[member.id] = member

    category = MagicMock(spec=discord.CategoryChannel)
    category.id = CATEGORY_ID
    category.channels = []
    guild.get_channel = lambda cid: category if cid == CATEGORY_ID else None

    next_channel_id = iter(range(80000, 80100))

    async def create_text_channel(name, category=None, overwrites=None):
        ch = MagicMock(spec=discord.TextChannel)
        ch.id = next(next_channel_id)
        ch.name = name
        ch.mention = f"<#{ch.id}>"
        msg = MagicMock()
        msg.id = ch.id + 1
        msg.pin = AsyncMock()
        ch.send = AsyncMock(return_value=msg)
        ch.delete = AsyncMock()
        category.channels.append(ch)
        return ch

    guild.create_text_channel = create_text_channel

    # ── Database: panels and tickets, read with their guild filter ──
    panels = {(GUILD_ID, PANEL_ID): {
        "panel_id": PANEL_ID, "guild_id": GUILD_ID, "ticket_category_id": CATEGORY_ID,
        "staff_roles": [], "open_tickets_count": 0, "role_ban_ticket_id": None,
    }}
    tickets: list[dict] = []
    counter = {"n": 0}

    async def get_panel(guild_id, panel_id):
        return panels.get((guild_id, panel_id))

    async def count_user_tickets_on_panel(guild_id, panel_id, user_id):
        return sum(1 for t in tickets if t["guild_id"] == guild_id and t["panel_id"] == panel_id
                   and t["creator_id"] == user_id and not t["closed"])

    async def reserve_ticket_number(guild_id, panel_id):
        counter["n"] += 1
        return f"{counter['n']:04d}"

    async def create_ticket(**kw):
        tickets.append({**kw, "closed": False})
        panels[(kw["guild_id"], kw["panel_id"])]["open_tickets_count"] += 1

    monkeypatch.setattr(ppv.tm, "get_panel", get_panel)
    monkeypatch.setattr(ppv.tm, "count_user_tickets_on_panel", count_user_tickets_on_panel)
    monkeypatch.setattr(ppv.tm, "reserve_ticket_number", reserve_ticket_number)
    monkeypatch.setattr(ppv.tm, "create_ticket", create_ticket)
    # Subscriptions: a plain member on a plain server.
    monkeypatch.setattr(ppv, "is_vip", lambda uid: False)
    monkeypatch.setattr(ppv, "is_gold", lambda gid: False)
    ppv._open_cooldowns.clear()

    # ── Clock ──
    now = {"t": 1_800_000_000}
    monkeypatch.setattr(ppv.time, "time", lambda: now["t"])

    button = ppv.OpenTicketButton(PANEL_ID)

    first = FakeInteraction(user=member, guild=guild)
    await button.callback(first)
    now["t"] += 31  # past TICKET_COOLDOWN_SECONDS (30)
    second = FakeInteraction(user=member, guild=guild)
    await button.callback(second)

    modals = first.modals + second.modals
    for modal in modals:
        modal.raison._value = "besoin d'aide"
        await modal.on_submit(FakeInteraction(user=member, guild=guild))

    mine = [t for t in tickets if t["creator_id"] == member.id and not t["closed"]]
    assert len(mine) <= MAX_TICKETS_USER_DEFAULT, (
        f"A member opened {len(mine)} tickets on one panel at the same time; "
        f"the limit is {MAX_TICKETS_USER_DEFAULT}."
    )
