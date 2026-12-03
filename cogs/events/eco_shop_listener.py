"""
cogs/events/eco_shop_listener.py — Boutique économie : fin des rôles
temporaires et des boosts.

commands.Cog avec setup() → chargé automatiquement (cf. bot.py).

Toutes les 60 secondes, les achats arrivés à échéance sont traités :
  - rôle temporaire : le rôle est retiré au membre (sauf si un autre achat
    actif lui donne encore ce rôle), puis un log est envoyé. Si le bot ne
    peut pas le retirer (permission/hiérarchie changée), le log le signale
    pour que le staff le retire à la main — l'achat est quand même clôturé
    pour ne pas réessayer en boucle ;
  - boost : simplement clôturé (le daily ne le compte déjà plus).

Si le bot était hors ligne, tout ce qui a expiré entre-temps est traité au
premier passage.
"""
from __future__ import annotations

import logging

import discord
from discord.ext import commands, tasks

from utils.managers.eco_log_manager import log_role_expired
from utils.managers.eco_shop_manager import due_expirations, end_purchase, role_still_owed

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60


class EcoShopListener(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.check_expirations.start()

    async def cog_unload(self) -> None:
        self.check_expirations.cancel()

    @tasks.loop(seconds=CHECK_INTERVAL_SECONDS)
    async def check_expirations(self) -> None:
        try:
            due = await due_expirations()
        except Exception:
            log.exception("[ECO_SHOP] Lecture des expirations échouée")
            return
        for purchase in due:
            try:
                await self.expire(purchase)
            except Exception:
                log.exception("[ECO_SHOP] Expiration de l'achat %s échouée", purchase["id"])

    @check_expirations.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def expire(self, purchase: dict) -> None:
        if purchase["item_type"] != "temp_role" or not purchase.get("role_id"):
            await end_purchase(purchase["id"], "expired")
            return

        guild = self.bot.get_guild(purchase["guild_id"])
        role = guild.get_role(purchase["role_id"]) if guild else None
        if guild is None or role is None:
            # Bot plus sur le serveur ou rôle supprimé : rien à retirer.
            await end_purchase(purchase["id"], "expired")
            return
        member = guild.get_member(purchase["user_id"])
        if member is None:
            # Absent du cache ≠ parti : on demande à Discord avant d'abandonner.
            try:
                member = await guild.fetch_member(purchase["user_id"])
            except discord.NotFound:
                await end_purchase(purchase["id"], "expired")
                return
            except discord.HTTPException:
                return  # erreur passagère : on réessaiera au prochain passage

        removed = True
        if role in member.roles and not await role_still_owed(
            guild.id, member.id, role.id, exclude_id=purchase["id"]
        ):
            try:
                await member.remove_roles(role, reason="Boutique : rôle temporaire terminé")
            except discord.HTTPException:
                removed = False
                log.warning("[ECO_SHOP] Retrait du rôle %s impossible (guild=%s, user=%s)",
                            role.id, guild.id, member.id)

        await end_purchase(purchase["id"], "expired")
        await log_role_expired(guild, purchase, removed=removed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EcoShopListener(bot))
