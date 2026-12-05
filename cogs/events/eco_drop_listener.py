"""
cogs/events/eco_drop_listener.py — Drops (/eco drop) : bouton persistant + fermeture à l'échéance.

  - Enregistre le bouton « Récupérer » (DynamicItem) : les drops en cours
    restent cliquables après un redémarrage du bot.
  - Toutes les CHECK_INTERVAL_SECONDS, ferme les drops dont le délai est
    dépassé et met à jour leur message (« Drop terminé », gagnants).
    Si le bot était hors ligne, les drops expirés entre-temps sont fermés au
    premier passage.
"""
from __future__ import annotations

import logging

from discord.ext import commands, tasks

from utils.managers import eco_drop_manager as drops
from views.eco.drop_view import DropClaimButton, refresh_message

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 30


class EcoDropListener(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.close_expired.start()

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(DropClaimButton)

    async def cog_unload(self) -> None:
        self.close_expired.cancel()
        try:
            self.bot.remove_dynamic_items(DropClaimButton)
        except Exception:
            pass

    @tasks.loop(seconds=CHECK_INTERVAL_SECONDS)
    async def close_expired(self) -> None:
        try:
            due = await drops.due_drops()
        except Exception:
            log.exception("[ECO_DROP] Lecture des drops expirés échouée")
            return
        for drop in due:
            try:
                if not await drops.end_drop(drop["id"], "expired"):
                    continue
                fresh = await drops.get_drop(drop["id"]) or drop
                await refresh_message(self._message(fresh), fresh)
            except Exception:
                log.exception("[ECO_DROP] Fermeture du drop %s échouée", drop["id"])

    def _message(self, drop: dict):
        """Message du drop (sans requête : PartialMessage), None si salon introuvable."""
        if not drop.get("message_id"):
            return None
        channel = self.bot.get_channel(drop["channel_id"])
        if channel is None or not hasattr(channel, "get_partial_message"):
            return None
        return channel.get_partial_message(drop["message_id"])

    @close_expired.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EcoDropListener(bot))
