"""
Proofs (cybedefend-audit): rights of the /mod commands.

1. /mod historique is given as "consult the history" (mod_permission_manager:
   mod_historique). Its "Retirer" button deletes the sanction through
   purge_sanction, which also lifts the active ban or mute: a moderator who
   may only read the history unbans members without holding mod_unban.
2. utils/mod_hierarchy.validate_sanction_target skips the role-hierarchy check
   for any Administrator: an administrator low in the hierarchy bans, kicks,
   mutes, tempbans, softbans, warns or renames an administrator ranked above
   them, which Discord itself refuses and /config role_all refuses
   (views/role_all/config_view.py:_admin_can_manage).

Only Discord, the database and the log channel are replaced.

Raw run (each proof fails on its own assertion):
    python -m pytest -p no:cacheprovider --runxfail -q tests/security/test_security_mod_rights.py
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from _fakes_discord import FakeInteraction, FakeRole, find_buttons, make_guild, make_member

GUILD_ID = 1111
OTHER_GUILD_ID = 2222
OWNER_ID = 10
HIST_ROLE_ID = 501


# ============================================================
# 1. /mod historique -> "Retirer" lifts a ban
# ============================================================

class _FakeRow:
    def __init__(self, data: dict):
        self.data = data

    def to_dict(self):
        return dict(self.data)


class _FakeSession:
    def __init__(self, table: dict):
        self.table = table

    async def get(self, model, key):
        data = self.table.get(key)
        return _FakeRow(data) if data is not None else None

    async def delete(self, row):
        self.table.pop(row.data["id"], None)

    async def flush(self):
        pass


def _fake_get_session(table):
    class _Ctx:
        async def __aenter__(self):
            return _FakeSession(table)

        async def __aexit__(self, *exc):
            return False

    return lambda: _Ctx()


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_history_reader_cannot_lift_a_ban(monkeypatch):
    import cogs.mod.mod_historique as cmd
    import utils.managers.mod_permission_manager as perm_mgr
    import utils.managers.mod_sanction_manager as sanction_mgr
    from utils.db.models.mod_sanction import SanctionType

    guild = make_guild(GUILD_ID, owner_id=OWNER_ID)
    hist_role = FakeRole(HIST_ROLE_ID, 3)
    # A moderator whose only /mod right is "mod_historique" (read the history).
    reader = make_member(20, guild=guild, top_role=hist_role, roles=[hist_role])
    guild._members[reader.id] = reader

    # Role grants, read with their guild and key, as the real table is.
    grants = {(GUILD_ID, "mod_historique"): [HIST_ROLE_ID]}

    async def fake_get_roles(guild_id, key):
        return list(grants.get((guild_id, key), []))

    monkeypatch.setattr(perm_mgr, "get_roles", fake_get_roles)
    perm_mgr._cache.clear()

    banned_user_id = 30
    sanctions = {
        "S1": {
            "id": "S1", "guild_id": GUILD_ID, "user_id": banned_user_id, "moderator_id": 40,
            "type": SanctionType.BAN.value, "reason": "raid", "active": True, "revoked_at": None,
            "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        },
        "S2": {
            "id": "S2", "guild_id": OTHER_GUILD_ID, "user_id": banned_user_id, "moderator_id": 41,
            "type": SanctionType.WARN.value, "reason": "other server", "active": True, "revoked_at": None,
            "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        },
    }

    async def fake_history(guild_id, user_id, limit=100):
        return [dict(s) for s in sanctions.values() if s["guild_id"] == guild_id and s["user_id"] == user_id]

    async def fake_stats(guild_id, user_id):
        return {}

    async def allow(*args, **kwargs):
        return True

    monkeypatch.setattr(cmd, "verifier_ban_utilisateur", allow)
    monkeypatch.setattr(cmd, "verifier_commande", allow)
    monkeypatch.setattr(cmd, "tracker_commande", AsyncMock())
    monkeypatch.setattr(cmd, "get_user_history", fake_history)
    monkeypatch.setattr(cmd, "get_user_stats", fake_stats)
    monkeypatch.setattr(sanction_mgr, "get_session", _fake_get_session(sanctions))
    monkeypatch.setattr(sanction_mgr, "log_mod_action", AsyncMock())

    banned_user = make_member(banned_user_id, guild=guild, top_role=FakeRole(1, 1))

    # /mod historique utilisateur:<banned user>
    inter = FakeInteraction(user=reader, guild=guild)
    await cmd.mod_historique.callback(inter, banned_user)
    view = inter.sent[-1]["view"]

    # Click "Retirer" on the ban, then "Confirmer".
    click = FakeInteraction(user=reader, guild=guild)
    assert await view.interaction_check(click)
    await find_buttons(view, "Retirer")[0].callback(click)
    confirm_view = click.edits[-1]["view"]

    confirm = FakeInteraction(user=reader, guild=guild)
    assert await confirm_view.interaction_check(confirm)
    await find_buttons(confirm_view, "Confirmer")[0].callback(confirm)

    assert not guild.unban.await_count and "S1" in sanctions, (
        "A moderator who holds only mod_historique (read the history) lifted an active ban: "
        f"guild.unban awaited {guild.unban.await_count} time(s), sanction S1 "
        f"{'deleted' if 'S1' not in sanctions else 'kept'}."
    )


# ============================================================
# 2. Administrator below the target: hierarchy skipped
# ============================================================

def _admin_vs_higher_admin():
    guild = make_guild(GUILD_ID, owner_id=OWNER_ID, bot_top_position=50)
    low_admin_role = FakeRole(601, 5, name="Admin")
    head_admin_role = FakeRole(602, 20, name="Head admin")
    actor = make_member(20, guild=guild, top_role=low_admin_role, administrator=True)
    target = make_member(21, guild=guild, top_role=head_admin_role, administrator=True)
    guild._members[actor.id] = actor
    guild._members[target.id] = target
    return guild, actor, target


async def _run_sanction(monkeypatch, sanction_name: str, apply_attr: str, duration: int | None = None):
    import views.mod.sanction_builder_view as sbv
    from utils.managers.mod_sanction_manager import SanctionType

    guild, actor, target = _admin_vs_higher_admin()
    applied = AsyncMock(return_value={"id": "X1"})
    # The managers call Discord and write the database: replaced by a recorder.
    monkeypatch.setattr(sbv, apply_attr, applied)

    view = sbv.SanctionBuilderView(
        sanction_type=SanctionType[sanction_name], guild=guild, moderator_id=actor.id,
    )
    view.notify_mp = False
    view.reason = "test reason"
    view.duration_seconds = duration

    select = FakeInteraction(user=actor, guild=guild)
    assert await view.interaction_check(select)
    await view._on_select_target(select, [target.id])

    confirm = FakeInteraction(user=actor, guild=guild)
    view.target = view.target or target  # even if the select were refused, the confirm must refuse
    await view._on_confirm(confirm)

    assert applied.await_count == 0, (
        f"An administrator ranked below the target (top role 5 < 20) applied a "
        f"{sanction_name} to them through the panel; Discord refuses this to the same administrator."
    )


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_ban_a_higher_ranked_admin(monkeypatch):
    await _run_sanction(monkeypatch, "BAN", "apply_ban")


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_kick_a_higher_ranked_admin(monkeypatch):
    await _run_sanction(monkeypatch, "KICK", "apply_kick")


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_mute_a_higher_ranked_admin(monkeypatch):
    await _run_sanction(monkeypatch, "MUTE", "apply_mute", duration=600)


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_tempban_a_higher_ranked_admin(monkeypatch):
    await _run_sanction(monkeypatch, "TEMPBAN", "apply_tempban", duration=86400)


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_softban_a_higher_ranked_admin(monkeypatch):
    await _run_sanction(monkeypatch, "SOFTBAN", "apply_softban")


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_warn_a_higher_ranked_admin(monkeypatch):
    await _run_sanction(monkeypatch, "WARN", "apply_warn")


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_rename_a_higher_ranked_admin(monkeypatch):
    import views.mod.rename_builder_view as rbv

    guild, actor, target = _admin_vs_higher_admin()
    applied = AsyncMock(return_value={"new_nickname": "renamed"})
    monkeypatch.setattr(rbv, "apply_rename", applied)

    view = rbv.RenameBuilderView(guild=guild, moderator_id=actor.id)
    view.reason = "test reason"
    view.new_nickname = "renamed"
    view.nickname_set = True

    select = FakeInteraction(user=actor, guild=guild)
    await view._on_select_target(select, [target.id])
    view.target = view.target or target

    confirm = FakeInteraction(user=actor, guild=guild)
    await view._on_confirm(confirm)

    assert applied.await_count == 0, (
        "An administrator ranked below the target (top role 5 < 20) renamed them through /mod rename."
    )


def test_control_non_admin_moderator_is_refused_on_a_higher_member():
    """Control: the same check refuses a non-administrator moderator (the guarantee exists)."""
    from utils.mod_hierarchy import validate_sanction_target

    guild, actor, target = _admin_vs_higher_admin()
    actor.guild_permissions = __import__("discord").Permissions(administrator=False)
    inter = FakeInteraction(user=actor, guild=guild)
    assert validate_sanction_target(inter, target) is not None
