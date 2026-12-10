"""
Proof (cybedefend-audit): /config role_reaction lets an administrator hand out a
role ranked above their own.

views/reaction_role/config_view.py:_validate_role_for_couple refuses a role at or
above the actor's top role, except when the actor is an Administrator. The command
is reachable only by administrators (check_admin), so the check never applies: an
administrator low in the hierarchy attaches a higher administrator role to an emoji,
reacts, and the listener gives it to them. /config role_all refuses the same role
(views/role_all/config_view.py:_admin_can_manage).

Raw run:
    python -m pytest -p no:cacheprovider --runxfail -q tests/security/test_security_reaction_role.py
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from _fakes_discord import FakeInteraction, FakeRole, find_buttons, make_guild, make_member

GUILD_ID = 1111
OWNER_ID = 10


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/privilege-escalation")
async def test_security_admin_cannot_attach_a_role_above_their_own_to_a_reaction(monkeypatch):
    import utils.managers.reaction_role_manager as rr_mgr
    import views.reaction_role.config_view as rr_view
    from views._components.select_page import SelectPageView

    # Gold status is a subscription lookup: a plain server.
    monkeypatch.setattr(rr_view, "is_gold", lambda gid: False)
    monkeypatch.setattr(rr_mgr, "is_gold", lambda gid: False)

    guild = make_guild(GUILD_ID, owner_id=OWNER_ID, bot_top_position=50)
    admin_role = FakeRole(601, 5, name="Admin")
    head_admin_role = FakeRole(602, 20, name="Head admin")  # below the bot, above the actor
    guild._roles = {r.id: r for r in (admin_role, head_admin_role)}
    actor = make_member(20, guild=guild, top_role=admin_role, administrator=True)
    guild._members[actor.id] = actor

    bot = MagicMock()
    bot.get_guild = lambda gid: guild if gid == GUILD_ID else None

    data = {"text": "Choisis ton rôle", "couples": [], "channel": None}
    view = await rr_view.create_reaction_role_view(GUILD_ID, bot, "create", data, actor.id)

    # "Ajouter un couple" -> emoji modal
    click = FakeInteraction(user=actor, guild=guild)
    assert await view.interaction_check(click)
    await find_buttons(view, "Ajouter un couple")[0].callback(click)
    modal = click.modals[-1]
    modal.input._value = "🎮"

    submit = FakeInteraction(user=actor, guild=guild)
    await modal.on_submit(submit)
    page = submit.edits[-1]["view"]
    assert isinstance(page, SelectPageView)

    # Role select: the "Head admin" role, ranked above the actor.
    pick = FakeInteraction(user=actor, guild=guild)
    assert await page.interaction_check(pick)
    await page._on_select_role(pick, [head_admin_role.id])

    assert all(c["role_id"] != head_admin_role.id for c in data["couples"]), (
        "An administrator whose top role is at position 5 attached the role at position 20 "
        f"to a reaction: couples = {data['couples']}"
    )
