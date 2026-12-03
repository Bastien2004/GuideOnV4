"""
cogs/events/autorole_listener.py — Attribution automatique de rôles à l'arrivée.

  - Arrivée : les rôles configurés sont donnés en une seule requête. Sont
    ignorés (avec un avertissement en console) les rôles supprimés, gérés
    par Discord (Booster…), au-dessus du bot, porteurs de permissions
    sensibles, et le 3e emplacement si le serveur n'est plus Gold+ (cf.
    utils/autorole_logic.py).
  - Rattrapage : toutes les CHECKPOINT_MINUTES, autorole_configs.checked_at
    est mis à jour (le bot est en ligne). Au démarrage (on_ready), les
    membres arrivés après ce moment — donc pendant la coupure — reçoivent
    leurs rôles, sur les serveurs dont la liste des membres est complète.
    Les membres arrivés AVANT ne sont jamais touchés (un rôle retiré
    volontairement, ex. « Non vérifié », n'est pas redonné).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import discord
from discord.ext import commands, tasks

from utils.autorole_logic import apply_autoroles, configured_roles
from utils.managers.autorole_manager import catchup_points, load_autorole_config, touch_checked

log = logging.getLogger(__name__)

CHECKPOINT_MINUTES = 2
# Marge de sécurité : le dernier checked_at peut avoir jusqu'à 2 min de retard.
CATCHUP_MARGIN = timedelta(minutes=3)


def _member_cache_complete(guild: discord.Guild) -> bool:
    return guild.chunked and len(guild.members) >= (guild.member_count or 0)


# ============================================================
#  🧩 Class principale
# ============================================================

class AutoRoleListener(commands.Cog):
    """Attribution automatique de rôle."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Le rattrapage doit lire checked_at AVANT que la boucle ne le mette à jour.
        self._caught_up = asyncio.Event()
        self.checkpoint.start()

    async def cog_unload(self) -> None:
        self.checkpoint.cancel()

    async def give_roles(self, member: discord.Member, cfg: dict, *, reason: str) -> list[discord.Role]:
        guild = member.guild
        roles, skipped = configured_roles(guild, cfg)
        for key, why in skipped.items():
            log.warning("[AUTOROLE_LISTENER] %s ignoré (guild=%d) : %s", key, guild.id, why.split("\n")[0])
        if not roles:
            return []
        try:
            added = await apply_autoroles(member, roles, reason=reason)
        except discord.Forbidden:
            log.warning("[AUTOROLE_LISTENER] Permission refusée pour attribuer les rôles à %d (guild=%d)", member.id, guild.id)
            return []
        except discord.HTTPException:
            log.exception("[AUTOROLE_LISTENER] Erreur HTTP lors de l'attribution des rôles à %d (guild=%d)", member.id, guild.id)
            return []
        if added:
            log.info("[AUTOROLE_LISTENER] %d rôle(s) attribués à %s (%d) sur guild=%d : %s",
                     len(added), member.display_name, member.id, guild.id, [r.name for r in added])
        return added

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Action à faire lorsqu'un membre rejoint le serveur."""

        if member.bot:
            return
        cfg = await load_autorole_config(member.guild.id)
        if not cfg.get("auto_role_active"):
            return
        await self.give_roles(member, cfg, reason="AutoRôle — arrivée sur le serveur")

    # ------------------------------------------------------------------
    # Rattrapage des arrivées pendant une coupure
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        try:
            await self._catch_up()
        finally:
            self._caught_up.set()

    async def _catch_up(self) -> None:
        try:
            points = await catchup_points()
        except Exception:
            log.exception("[AUTOROLE_LISTENER] Lecture des points de rattrapage échouée")
            return
        total = 0
        done: list[int] = []
        for guild in self.bot.guilds:
            since = points.get(guild.id)
            if since is None or not _member_cache_complete(guild):
                continue
            try:
                cfg = await load_autorole_config(guild.id)
                if not cfg.get("auto_role_active"):
                    continue
                limit = since - CATCHUP_MARGIN
                for member in list(guild.members):
                    if member.bot or member.joined_at is None or member.joined_at < limit:
                        continue
                    if await self.give_roles(member, cfg, reason="AutoRôle — rattrapage (arrivée pendant une coupure du bot)"):
                        total += 1
                done.append(guild.id)
            except Exception:
                log.exception("[AUTOROLE_LISTENER] Rattrapage échoué (guild=%s)", guild.id)
        if done:
            await touch_checked(done)
        if total:
            log.info("[AUTOROLE_LISTENER] Rattrapage : rôles donnés à %d membre(s) arrivés pendant la coupure", total)

    @tasks.loop(minutes=CHECKPOINT_MINUTES)
    async def checkpoint(self) -> None:
        try:
            await touch_checked()
        except Exception:
            log.exception("[AUTOROLE_LISTENER] Mise à jour de checked_at échouée")

    @checkpoint.before_loop
    async def _before_checkpoint(self) -> None:
        await self.bot.wait_until_ready()
        await self._caught_up.wait()


# ============================================================
#  💻 Setup BOT
# ============================================================

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AutoRoleListener(bot))
