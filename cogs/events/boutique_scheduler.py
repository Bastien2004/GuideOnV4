"""
cogs/events/boutique_scheduler.py — Fins d'abonnement, rappels et effets de la boutique.
"""

from __future__ import annotations

import logging

from discord.ext import commands, tasks

from utils.boutique.effects import apply_effects, recipient, reminder_dm, send_dm
from utils.managers import boutique_subscription_manager as subs

log = logging.getLogger(__name__)

CHECK_INTERVAL_MINUTES = 2


class BoutiqueScheduler(commands.Cog):
    """Termine ce qui est arrivé à échéance et prévient les personnes concernées."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.check.start()

    async def cog_unload(self) -> None:
        self.check.cancel()

    @tasks.loop(minutes=CHECK_INTERVAL_MINUTES)
    async def check(self) -> None:
        try:
            await apply_effects(self.bot, await subs.close_due())
            for sub in await subs.take_reminders():
                await send_dm(self.bot, recipient(sub), reminder_dm(self.bot, sub))
        except Exception:
            log.exception("[BOUTIQUE] Vérification des échéances échouée")

    @check.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BoutiqueScheduler(bot))
