"""
Proofs (cybedefend-audit): a user banned from GuideOn still uses the bot's
public buttons that pay or enter a draw.

The bot ban is enforced only inside each slash command
(utils/botbancmd.verifier_ban_utilisateur). The persistent buttons registered
as DynamicItem — the /eco drop "Récupérer" button (views/eco/drop_view.py) and
the giveaway "Participer" button (views/giveaway/join_button.py) — never call
it, and nothing global (no tree/interaction check) does it for them.

Database: real SQLite with the repository's models. Discord: mocks.

Raw run (each proof fails on its own assertion):
    pytest -p no:cacheprovider --runxfail -q tests/security/test_security_bot_ban_buttons.py
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.security._area_fakes import ban_from_bot, fake_guild, fake_interaction, fake_member, use_sqlite

GUILD_ID = 111
BANNED_ID = 4242
ADMIN_ID = 7


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/unprotected-alternate-path")
async def test_security_bot_banned_user_cannot_claim_an_eco_drop(tmp_path, monkeypatch):
    from utils.db.models import BotBan, EcoAccount, EcoConfig, EcoDrop, EcoDropClaim, EcoTransactionLog
    from utils.gestion_ban import est_banni
    from utils.managers import eco_drop_manager as drops
    from utils.managers.eco_manager import get_balance
    from views.eco.drop_view import DropClaimButton

    await use_sqlite(tmp_path, monkeypatch, [BotBan, EcoAccount, EcoConfig, EcoDrop, EcoDropClaim, EcoTransactionLog])

    # An administrator launches a money drop of 50 000 in the server.
    drop = await drops.create_drop(GUILD_ID, 222, ADMIN_ID, reward_type="money", amount=50_000, winners_max=1)

    # The GuideOn team has banned this user from the bot.
    await ban_from_bot(BANNED_ID)
    assert (await est_banni(BANNED_ID))[0], "setup: the user must be banned from GuideOn"

    guild = fake_guild(GUILD_ID)
    member = fake_member(BANNED_ID, guild)
    interaction = fake_interaction(member, guild)

    # The banned user clicks "Récupérer" on the public drop message.
    await DropClaimButton(drop["id"]).callback(interaction)

    balance = (await get_balance(GUILD_ID, BANNED_ID))["balance"]
    claims = await drops.list_claims(drop["id"])
    assert balance == 0 and BANNED_ID not in claims, (
        f"A user banned from GuideOn claimed the drop: balance {balance}, winners {claims}"
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/unprotected-alternate-path")
async def test_security_bot_banned_user_cannot_join_a_giveaway(tmp_path, monkeypatch):
    from utils.db.models import BotBan, Giveaway, GiveawayBlacklist, GiveawayParticipant
    from utils.gestion_ban import est_banni
    from utils.managers.giveaway_manager import create_giveaway, get_participants
    from views.giveaway.join_button import GiveawayJoinButton
    import utils.giveaway_logic as logic

    await use_sqlite(tmp_path, monkeypatch, [BotBan, Giveaway, GiveawayBlacklist, GiveawayParticipant])
    # The public panel refresh after a join edits a Discord message: Discord is not here.
    monkeypatch.setattr(logic, "schedule_panel_refresh", lambda *a, **k: None)

    gid = await create_giveaway(
        guild_id=GUILD_ID, channel_id=222, host_id=ADMIN_ID, prize="Nitro",
        winners_count=1, duration_seconds=int(timedelta(days=1).total_seconds()),
    )

    await ban_from_bot(BANNED_ID)
    assert (await est_banni(BANNED_ID))[0], "setup: the user must be banned from GuideOn"

    guild = fake_guild(GUILD_ID)
    member = fake_member(BANNED_ID, guild)
    interaction = fake_interaction(member, guild)

    # The banned user clicks "Participer" on the public giveaway panel.
    await GiveawayJoinButton(gid).callback(interaction)

    participants = await get_participants(gid)
    assert BANNED_ID not in participants, (
        f"A user banned from GuideOn entered giveaway {gid}: participants {participants}"
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/unprotected-alternate-path")
async def test_security_bot_banned_user_cannot_join_a_reaction_giveaway(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    import cogs.events.giveaway_listener as listener_module
    from utils.db.models import BotBan, Giveaway, GiveawayBlacklist, GiveawayParticipant
    from utils.db.models.giveaway import ENTRY_MODE_REACTION
    from utils.gestion_ban import est_banni
    from utils.giveaway_logic import REACTION_EMOJI
    from utils.managers.giveaway_manager import create_giveaway, get_participants, set_message_id

    await use_sqlite(tmp_path, monkeypatch, [BotBan, Giveaway, GiveawayBlacklist, GiveawayParticipant])
    monkeypatch.setattr(listener_module, "schedule_panel_refresh", lambda *a, **k: None)

    gid = await create_giveaway(
        guild_id=GUILD_ID, channel_id=222, host_id=ADMIN_ID, prize="Nitro", winners_count=1,
        duration_seconds=int(timedelta(days=1).total_seconds()), entry_mode=ENTRY_MODE_REACTION,
    )
    await set_message_id(gid, 9001)

    await ban_from_bot(BANNED_ID)
    assert (await est_banni(BANNED_ID))[0], "setup: the user must be banned from GuideOn"

    guild = fake_guild(GUILD_ID)
    member = fake_member(BANNED_ID, guild)
    member.send = AsyncMock()
    bot = MagicMock(name="Bot")
    bot.user.id = 1
    bot.get_guild = MagicMock(return_value=guild)
    cog = listener_module.GiveawayListener.__new__(listener_module.GiveawayListener)  # no background loop
    cog.bot = bot
    cog._dm_sent = set()

    # The banned user adds the 🎉 reaction on the giveaway message.
    payload = MagicMock(user_id=BANNED_ID, guild_id=GUILD_ID, channel_id=222, message_id=9001)
    payload.emoji = REACTION_EMOJI
    await listener_module.GiveawayListener.on_raw_reaction_add(cog, payload)

    participants = await get_participants(gid)
    assert BANNED_ID not in participants, (
        f"A user banned from GuideOn entered reaction giveaway {gid}: participants {participants}"
    )
