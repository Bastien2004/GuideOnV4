"""
Proof (cybedefend-audit): a user banned from GuideOn keeps every /ngstaff command.

The bot ban (/dev botban, table bot_bans) is GuideOn's global sanction: "Tu es
actuellement banni de l'utilisation de GuideOn". Every public command and every
/alpha, /iris and /delta command calls utils.botbancmd.verifier_ban_utilisateur
before acting (for example cogs/alpha/alpha_index.py:47, which needs the same
staff_alpha.op grade). The /ngstaff commands never call it: a banned user who
holds the staff_<server>.op grade still ranks, deranks, edits the staff list and
reconfigures the server through the bot.

Each test runs the real command callback as a banned op of the Alpha Discord.
Only Discord (the Interaction), the database reads of the managers and the
command-usage telemetry are replaced; the ban check itself runs for real on a
fake bot_bans table.

Raw run (each proof fails on its own assertion):
    pytest -p no:cacheprovider --runxfail -q tests/security/test_security_ngstaff_botban.py
Marked run:
    pytest -p no:cacheprovider -q tests/security/test_security_ngstaff_botban.py
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

ALPHA_GUILD_ID = 111111111111111111
BANNED_OP_ID = 222222222222222222
TARGET_ID = 333333333333333333


# ------------------------------------------------------------
# Fakes
# ------------------------------------------------------------

class _Response:
    """Behaves like discord.InteractionResponse: one response, then is_done()."""

    def __init__(self) -> None:
        self._done = False
        self.sent: list[dict] = []

    def is_done(self) -> bool:
        return self._done

    async def defer(self, **kwargs) -> None:
        self._done = True

    async def send_message(self, *args, **kwargs) -> None:
        self._done = True
        self.sent.append(kwargs)


def _interaction(user_id: int = BANNED_OP_ID, guild_id: int = ALPHA_GUILD_ID):
    user = MagicMock(spec=discord.Member)
    user.id = user_id
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    it = MagicMock(spec=discord.Interaction)
    it.user = user
    it.guild = guild
    it.guild_id = guild_id
    it.response = _Response()
    it.followup = MagicMock()
    it.followup.send = AsyncMock()
    it.client = MagicMock()
    return it


def _views_sent(it) -> list:
    return [c.kwargs.get("view") for c in it.followup.send.await_args_list]


@pytest.fixture
def banned_op(monkeypatch):
    """A user banned from GuideOn (active ban) who holds staff_alpha.op on the Alpha Discord."""
    from utils.datetime_utils import now_utc
    from utils.managers import bot_ban_manager, command_toggle_manager
    import utils.ng_server_check as ng_server_check
    import utils.perm_check as perm_check

    # bot_bans table: one active ban, read through the real is_banned/get_ban_info.
    now = now_utc()
    ban_row = {
        "discord_id": BANNED_OP_ID,
        "raison": "abus",
        "moderator_id": 1,
        "date_ban": now - timedelta(days=1),
        "expiration": now + timedelta(days=30),
    }

    async def fake_bans_from_db():
        return [dict(ban_row)]

    monkeypatch.setattr(bot_ban_manager, "_load_from_db", fake_bans_from_db)
    bot_ban_manager._invalidate()

    # command_control table: empty, so every command is enabled.
    async def fake_toggles_from_db():
        return {}

    monkeypatch.setattr(command_toggle_manager, "_load_from_db", fake_toggles_from_db)
    command_toggle_manager._invalidate()

    # RBAC: the banned user holds staff_alpha.op and nothing else.
    async def fake_has_grade(discord_id: int, grade_slug: str) -> bool:
        return discord_id == BANNED_OP_ID and grade_slug == "staff_alpha.op"

    monkeypatch.setattr(perm_check, "has_grade", fake_has_grade)

    # ng_servers table: the Alpha Discord only.
    alpha = SimpleNamespace(name="alpha", display_name="Alpha", guild_id=ALPHA_GUILD_ID)
    monkeypatch.setattr(
        ng_server_check, "get_server_by_guild",
        lambda gid: alpha if gid == ALPHA_GUILD_ID else None,
    )
    yield
    bot_ban_manager._invalidate()
    command_toggle_manager._invalidate()


async def _no_tracking(*args, **kwargs):
    return True


# ------------------------------------------------------------
# Control: the sibling /alpha index refuses the same banned op
# ------------------------------------------------------------

async def test_control_alpha_index_refuses_the_banned_op(banned_op, monkeypatch):
    import cogs.alpha.alpha_index as mod
    import utils.ng_check_discord as ng_check_discord

    alpha = SimpleNamespace(name="alpha", display_name="Alpha", guild_id=ALPHA_GUILD_ID)
    monkeypatch.setattr(ng_check_discord, "get_server_by_guild",
                        lambda gid: alpha if gid == ALPHA_GUILD_ID else None)
    monkeypatch.setattr(mod, "tracker_commande", _no_tracking)
    load_cfg = AsyncMock(return_value={})
    monkeypatch.setattr(mod, "load_rank_config", load_cfg)

    it = _interaction()
    await mod.index.callback(it)

    load_cfg.assert_not_awaited()
    assert it.response.sent, "the banned op was refused with the ban message"


# ------------------------------------------------------------
# Proofs
# ------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/rights-kept-after-removal")
async def test_security_bot_banned_op_cannot_rank_a_member(banned_op, monkeypatch):
    import cogs.ngstaff.ngstaff_rank as mod

    monkeypatch.setattr(mod, "tracker_commande", _no_tracking)
    monkeypatch.setattr(mod, "load_rank_config", AsyncMock(return_value={}))
    monkeypatch.setattr(mod, "get_staff_member", AsyncMock(return_value=None))
    rank = AsyncMock(return_value=SimpleNamespace(new_nick=None, builder_pseudo=None,
                                                  label="Administrateur", extra_warning=None))
    monkeypatch.setattr(mod, "execute_grade_rank", rank)

    membre = MagicMock(spec=discord.Member)
    membre.id = TARGET_ID
    it = _interaction()
    await mod.ngstaff_rank.callback(
        it, membre, "Pseudo", app_commands.Choice(name="Grade (Staff)", value="grade"), "administrateur",
    )

    assert rank.await_count == 0, (
        "A user banned from GuideOn ranked a member to Administrateur through /ngstaff rank "
        f"(execute_grade_rank called {rank.await_count} time)"
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/rights-kept-after-removal")
async def test_security_bot_banned_op_cannot_derank_a_member(banned_op, monkeypatch):
    import cogs.ngstaff.ngstaff_derank as mod
    from views.ngstaff.derank_view import DerankConfirmView

    monkeypatch.setattr(mod, "tracker_commande", _no_tracking)
    monkeypatch.setattr(mod, "get_staff_member",
                        AsyncMock(return_value={"discord_id": TARGET_ID, "grade": "guide", "pseudo": "P"}))
    monkeypatch.setattr(mod, "list_statut_defs", AsyncMock(return_value=[]))
    monkeypatch.setattr(mod, "load_rank_config", AsyncMock(return_value={}))
    built = []
    monkeypatch.setattr(mod, "DerankConfirmView",
                        lambda *a, **k: built.append((a, k)) or MagicMock(spec=DerankConfirmView))

    membre = MagicMock(spec=discord.Member)
    membre.id = TARGET_ID
    membre.display_name = "Target"
    it = _interaction()
    await mod.ngstaff_derank.callback(it, membre, None)

    assert not built, "A user banned from GuideOn was handed the derank confirmation of /ngstaff derank"


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/rights-kept-after-removal")
async def test_security_bot_banned_op_cannot_open_ngstaff_config(banned_op, monkeypatch):
    import cogs.ngstaff.ngstaff_config as mod
    from views.ngstaff.config_dashboard_view import NGStaffConfigDashboardView

    monkeypatch.setattr(mod, "tracker_commande", _no_tracking)

    it = _interaction()
    await mod.ngstaff_config.callback(it)

    dashboards = [v for v in _views_sent(it) if isinstance(v, NGStaffConfigDashboardView)]
    assert not dashboards, "A user banned from GuideOn opened the /ngstaff config dashboard of the Alpha Discord"


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/rights-kept-after-removal")
async def test_security_bot_banned_op_cannot_publish_the_stafflist(banned_op, monkeypatch):
    import cogs.ngstaff.ngstaff_stafflist as mod

    monkeypatch.setattr(mod, "tracker_commande", _no_tracking)
    monkeypatch.setattr(mod, "load_rank_config",
                        AsyncMock(return_value={"content_stafflist_channel_id": 444444444444444444}))
    monkeypatch.setattr(mod, "list_staff", AsyncMock(return_value=[]))
    monkeypatch.setattr(mod, "build_stafflist_view", lambda members, server: [MagicMock()])
    sync = AsyncMock(return_value=True)
    monkeypatch.setattr(mod, "sync_stafflist_messages", sync)

    it = _interaction()
    channel = MagicMock()
    channel.mention = "#staff"
    it.client.get_channel = MagicMock(return_value=channel)
    await mod.ngstaff_stafflist.callback(it)

    assert sync.await_count == 0, (
        "A user banned from GuideOn posted the staff list in the Alpha Discord through /ngstaff stafflist"
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/rights-kept-after-removal")
async def test_security_bot_banned_op_cannot_edit_the_stafflist(banned_op, monkeypatch):
    import cogs.ngstaff.ngstaff_edit_stafflist as mod
    from views.ngstaff.edit_list_view import EditListView

    monkeypatch.setattr(mod, "tracker_commande", _no_tracking)
    monkeypatch.setattr(mod, "list_staff", AsyncMock(return_value=[]))

    it = _interaction()
    await mod.ngstaff_edit_stafflist.callback(it)

    editors = [v for v in _views_sent(it) if isinstance(v, EditListView)]
    assert not editors, "A user banned from GuideOn opened the staff list editor of /ngstaff edit_stafflist"
