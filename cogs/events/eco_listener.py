"""
cogs/events/eco_listener.py — Économie : un membre qui quitte le serveur
perd son argent (solde remis à 0, sortie du classement).

commands.Cog avec setup() → chargé automatiquement par
_load_cogs_from_directory (cf. bot.py).

  - on_member_remove : remise à 0 immédiate + log dans le salon économie.
  - on_ready : rattrape les départs survenus pendant que le bot était
    hors ligne (uniquement sur les serveurs dont la liste des membres est
    complète, cf. eco_log_manager.reconcile_departures). on_ready peut se
    déclencher plusieurs fois (reconnexions) : l'opération est sans effet
    quand il n'y a rien à rattraper.

L'historique des transactions est conservé (ligne « Départ du serveur »).
"""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from utils.managers.eco_log_manager import handle_departure, reconcile_departures
from utils.managers.eco_manager import guild_ids_with_balances
from utils.managers.eco_shop_manager import guild_ids_with_active_purchases

log = logging.getLogger(__name__)


class EcoListener(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        try:
            await handle_departure(member.guild, member.id)
        except Exception:
            log.exception("[ECO] Remise à 0 au départ échouée (guild=%s, user=%s)", member.guild.id, member.id)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Seulement les serveurs qui ont des données économie (2 requêtes au
        # lieu de 2 par serveur où le bot est présent).
        try:
            concerned = await guild_ids_with_balances() | await guild_ids_with_active_purchases()
        except Exception:
            log.exception("[ECO] Lecture des serveurs à rattraper échouée")
            return
        total = 0
        for guild in [g for g in self.bot.guilds if g.id in concerned]:
            try:
                total += await reconcile_departures(guild)
            except Exception:
                log.exception("[ECO] Rattrapage des départs échoué (guild=%s)", guild.id)
        if total:
            log.info("[ECO] %d départ(s) rattrapé(s) au démarrage", total)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EcoListener(bot))
