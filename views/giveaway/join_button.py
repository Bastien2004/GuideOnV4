"""
views/giveaway/join_button.py — Bouton persistant « Participer ».
"""

from __future__ import annotations

import logging

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, DynamicItem, LayoutView, Separator, TextDisplay

from utils.container_universel import error_container, info_container
from utils.giveaway_logic import (JOIN_ALREADY, JOIN_OK, join_giveaway, leave_giveaway)
from views.giveaway.panel_view import JOIN_CUSTOM_ID_PREFIX, join_custom_id
from utils.system_colors import system_container

log = logging.getLogger(__name__)


# ============================================================
# 😂 Emojis
# ============================================================

EMOJI_REFRESH = "<:recharger:1495444327629852703>"

# ============================================================
# ⛏️ Fonctions utilitaires
# ============================================================

def _participation_view(message: str, giveaway_id: str, user_id: int, *, success: bool) -> LayoutView:
    """Réponse éphémère avec un bouton « Se retirer »."""

    view = LayoutView(timeout=180)
    c = system_container("giveaway")
    c.add_item(TextDisplay(("# <:giveaway:1495444416696156365> Participation **confirmée** !" if success else "# <:giveaway:1495444416696156365> Tu participes déjà à ce giveaway !")))
    c.add_item(Separator())
    c.add_item(TextDisplay(message))
    c.add_item(Separator())

    btn = Button(label="NE PLUS PARTICIPER", style=ButtonStyle.secondary, emoji=EMOJI_REFRESH)

    async def on_leave(inter: Interaction) -> None:
        if inter.user.id != user_id:
            await inter.response.send_message(view=error_container("Ce bouton ne t'est pas destiné."), ephemeral=True)
            return
        ok, msg = await leave_giveaway(inter.user, giveaway_id)
        await inter.response.edit_message(view=(info_container(msg) if ok else error_container(msg)))

    btn.callback = on_leave
    c.add_item(ActionRow(btn))
    view.add_item(c)
    return view


class GiveawayJoinButton(DynamicItem[Button], template=r"giveaway:join:(?P<gid>[0-9A-F]{8})"):
    """Bouton « Participer » de tous les panneaux de giveaway."""

    def __init__(self, giveaway_id: str) -> None:
        super().__init__(Button(
            label="Participer", emoji="🎉", style=ButtonStyle.success,
            custom_id=join_custom_id(giveaway_id),
        ))
        self.giveaway_id = giveaway_id

    @classmethod
    async def from_custom_id(cls, interaction: Interaction, item: Button, match, /) -> "GiveawayJoinButton":
        return cls(match["gid"])

    async def callback(self, interaction: Interaction) -> None:
        try:
            await interaction.response.defer(ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return

        member = interaction.user
        if not isinstance(member, discord.Member):
            await interaction.followup.send(view=error_container("Action impossible ici."), ephemeral=True)
            return
        
        if member.bot:
            return

        try:
            status, message, _ = await join_giveaway(member, self.giveaway_id)
        except Exception:
            log.exception("[Giveaway] Participation impossible (gid=%s, user=%s)", self.giveaway_id, member.id)
            await interaction.followup.send(
                view=error_container("Une erreur est survenue, réessaie dans quelques instants."),
                ephemeral=True,
            )
            return

        if status in (JOIN_OK, JOIN_ALREADY):
            view = _participation_view(message, self.giveaway_id, member.id, success=(status == JOIN_OK))
        else:
            view = error_container(message)
        await interaction.followup.send(view=view, ephemeral=True)


__all__ = ["GiveawayJoinButton", "JOIN_CUSTOM_ID_PREFIX"]