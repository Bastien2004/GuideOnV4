"""
Proofs (cybedefend-audit): /rappel create.

The text of a reminder is typed by any member and posted later BY THE BOT in the
channel where /rappel create was run (destination "salon", or the fallback when
the member's DMs are closed). cogs/events/reminder_scheduler.py sends it with no
allowed_mentions, and bot.py builds the bot with discord.py's default (every
mention allowed); views/rappel/creer_view.py neither escapes the text nor checks
that the member may write (or mention @everyone) in that channel.
utils/managers/reminder_manager.create_reminder counts the pending reminders,
then inserts, with no lock between the two.

Database: real SQLite with the repository's models. Discord: mocks.

Raw run (each proof fails on its own assertion):
    pytest -p no:cacheprovider --runxfail -q tests/security/test_security_reminders.py
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from tests.security._area_fakes import fake_guild, fake_interaction, fake_member, texts_of, use_sqlite

GUILD_ID = 111
CHANNEL_ID = 333
MEMBER_ID = 5150


def _channel(member_can_write: bool):
    channel = MagicMock(spec=discord.TextChannel, name="Channel")
    channel.id = CHANNEL_ID
    channel.send = AsyncMock()
    member_perms = discord.Permissions(view_channel=True, read_message_history=True,
                                       use_application_commands=True, send_messages=member_can_write,
                                       mention_everyone=False)
    channel.permissions_for = MagicMock(return_value=member_perms)
    return channel


async def _create_through_the_command(member, guild, channel, text: str, destination: str = "salon"):
    """/rappel create as Discord runs it: the command, then the view's buttons and modals."""
    from cogs.rappel.rappel_create import rappel_create

    interaction = fake_interaction(member, guild, channel=channel)
    await rappel_create.callback(interaction)
    sent = interaction.followup.send.await_args
    view = sent.kwargs.get("view") if sent else None
    if view is None or not hasattr(view, "_on_confirm"):
        return None  # the command refused to open the form
    # What the "Temps" and "Message" modals and the "Salon" button store.
    view.duration_seconds = 60
    view.reminder_message = text
    view.destination = destination
    confirm = fake_interaction(member, guild, channel=channel)
    confirm.response.is_done = MagicMock(return_value=True)
    await view._on_confirm(confirm)
    return view


async def _fire_due_reminders(channel):
    """Run the scheduler's real delivery on every stored reminder (clock moved past due_at)."""
    from cogs.events.reminder_scheduler import ReminderScheduler
    from utils.datetime_utils import now_utc
    from utils.managers.reminder_manager import get_due_reminders

    bot = MagicMock(name="Bot")
    bot.allowed_mentions = None  # bot.py:86 builds commands.Bot without allowed_mentions
    bot.get_channel = MagicMock(side_effect=lambda cid: channel if cid == CHANNEL_ID else None)
    scheduler = ReminderScheduler.__new__(ReminderScheduler)  # no background loop
    scheduler.bot = bot
    for reminder in await get_due_reminders(now_utc() + timedelta(days=1)):
        await scheduler._fire_reminder(reminder)


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_member_reminder_cannot_ping_everyone(tmp_path, monkeypatch):
    from utils.db.models import BotBan, CommandControl, CommandStatDaily
    from utils.db.models.reminder import Reminder

    await use_sqlite(tmp_path, monkeypatch, [BotBan, CommandControl, CommandStatDaily, Reminder])

    guild = fake_guild(GUILD_ID)
    member = fake_member(MEMBER_ID, guild)  # a plain member, no Mention Everyone right
    channel = _channel(member_can_write=True)

    await _create_through_the_command(member, guild, channel, "@everyone free nitro, click my link")
    await _fire_due_reminders(channel)

    assert channel.send.await_count == 1, "setup: the reminder must be delivered in the channel"
    kwargs = channel.send.await_args.kwargs
    text = texts_of(kwargs["view"])
    allowed = kwargs.get("allowed_mentions") or MagicMock(everyone=True, roles=True)  # None -> bot default: all
    pings_everyone = "@everyone" in text and bool(allowed.everyone)
    assert not pings_everyone, (
        "A plain member's reminder made the bot post a live @everyone ping "
        f"(allowed_mentions={kwargs.get('allowed_mentions')!r}, text={text!r})"
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/missing-role-check")
async def test_security_member_reminder_not_posted_where_member_cannot_write(tmp_path, monkeypatch):
    from utils.db.models import BotBan, CommandControl, CommandStatDaily
    from utils.db.models.reminder import Reminder

    await use_sqlite(tmp_path, monkeypatch, [BotBan, CommandControl, CommandStatDaily, Reminder])

    guild = fake_guild(GUILD_ID)
    member = fake_member(MEMBER_ID, guild)
    # A read-only channel (announcements, rules): the member may use slash commands, not write.
    channel = _channel(member_can_write=False)

    await _create_through_the_command(member, guild, channel, "text the member may not post here")
    await _fire_due_reminders(channel)

    posted = [texts_of(c.kwargs["view"]) for c in channel.send.await_args_list]
    assert not any("text the member may not post here" in t for t in posted), (
        f"The bot posted a member's text in a channel where that member cannot send messages: {posted}"
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/race-condition")
async def test_security_pending_reminder_limit_holds_under_concurrent_confirms(tmp_path, monkeypatch):
    from utils.datetime_utils import now_utc
    from utils.db.models.reminder import Reminder
    from utils.managers.reminder_manager import (MAX_PENDING_DEFAULT, ReminderLimitError, count_pending_for_user,
                                                 create_reminder)

    await use_sqlite(tmp_path, monkeypatch, [Reminder])
    monkeypatch.setattr("utils.managers.reminder_manager.is_vip_user", lambda uid: False)

    async def confirm(i: int):
        # What RappelCreerView._on_confirm calls when the member clicks "Créer le rappel".
        try:
            await create_reminder(user_id=MEMBER_ID, guild_id=GUILD_ID, channel_id=CHANNEL_ID, destination="mp",
                                  message=f"r{i}", due_at=now_utc() + timedelta(hours=1))
        except ReminderLimitError:
            pass

    # The member opened several /rappel create forms and clicks "Créer" on all of them at once.
    await asyncio.gather(*(confirm(i) for i in range(6)))

    pending = await count_pending_for_user(MEMBER_ID)
    assert pending <= MAX_PENDING_DEFAULT, (
        f"{pending} pending reminders stored for a non-VIP member whose limit is {MAX_PENDING_DEFAULT}"
    )
