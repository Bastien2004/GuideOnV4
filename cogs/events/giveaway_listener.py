"""
cogs/events/giveaway_listener.py — Gestion du système de giveaway.

- Boucle de clôture (toutes les 30 s) : clôture les giveaways expirés via
  utils.giveaway_logic.close_giveaway (tirage revérifié, clôture atomique,
  annonce + DM). Un giveaway dont le serveur n'est plus accessible (bot
  retiré) est annulé UNE fois au lieu d'être retenté et loggué toutes les
  30 s indéfiniment (audit 2026-12-01 n°10, vu en production sur ABF2BB28).
- Hygiène toutes les 10 minutes : suppression des giveaways jamais publiés
  (audit n°11) et des entrées de blacklist expirées (audit n°14).
- Participation : bouton persistant "Participer" (views/giveaway/
  join_button.py), enregistré ici au chargement du cog. Les giveaways créés
  avant le 2026-12-01 gardent la réaction 🎉 jusqu'à leur fin : les
  handlers de réaction ci-dessous ne concernent QUE ceux-là.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks
from discord.ui import LayoutView, Separator, TextDisplay

from utils.container_universel import error_container
from utils.db.models.giveaway import ENTRY_MODE_REACTION
from utils.giveaway_logic import (
    REACTION_EMOJI,
    check_eligibility,
    close_giveaway,
    schedule_panel_refresh,
)
from utils.managers.giveaway_manager import (
    add_participant,
    get_all_expired_giveaways,
    get_giveaway_by_message,
    purge_expired_blacklist,
    purge_orphan_giveaways,
    remove_participant,
)
from views.giveaway.join_button import GiveawayJoinButton
from utils.system_colors import system_container


log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 30
HOUSEKEEPING_EVERY = 20                     # passages → toutes les 10 minutes
ORPHAN_MAX_AGE = timedelta(minutes=15)


def _ensure_aware(dt):
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


async def _send_dm(member: discord.Member, view) -> None:
    """Envoie un DM en silence (Forbidden = DMs fermés)."""
    try:
        await member.send(view=view)
    except (discord.Forbidden, discord.HTTPException):
        pass


async def _remove_reaction_safely(channel, message_id: int, emoji, user) -> None:
    """Retire la réaction d'un user en silence (sans re-télécharger le message)."""
    try:
        await channel.get_partial_message(message_id).remove_reaction(emoji, user)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError):
        pass


def _build_participation_dm(guild: discord.Guild, giveaway: dict) -> LayoutView:
    """DM de confirmation — anciens giveaways à réaction uniquement."""
    view = LayoutView(timeout=None)
    c = system_container("giveaway")
    c.add_item(TextDisplay("# 🎉 Participation confirmée !"))
    c.add_item(Separator())
    c.add_item(TextDisplay(f"Tu participes maintenant au giveaway :\n**{giveaway['prize']}**"))
    end_time = _ensure_aware(giveaway["end_time"])
    c.add_item(TextDisplay(
        f"-# 🏠 Serveur : {guild.name}\n"
        f"-# 🆔 ID : `{giveaway['id']}`\n"
        f"-# 📅 Fin : <t:{int(end_time.timestamp())}:R>"
    ))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# GuideOn Studio · Bonne chance ! 🍀"))
    view.add_item(c)
    return view


# ======================================================
# =============== COG : GiveawayListener ===============
# ======================================================

class GiveawayListener(commands.Cog):
    """Cog responsable des giveaways : clôture auto, bouton, réactions héritées."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # Anti double-clôture côté boucle (et compatibilité avec l'API, qui
        # consulte ce set). La vraie garantie est claim_end() en base.
        self._ending: set[str] = set()
        # Anciens giveaways à réaction : un seul DM de confirmation par
        # (giveaway, membre) — avant, chaque réaction/retrait envoyait un DM.
        self._dm_sent: set[tuple[str, int]] = set()
        self._ticks = 0
        self.check_giveaways.start()
        log.info("[Giveaway] Listener démarré (intervalle clôture: %ds)", CHECK_INTERVAL_SECONDS)

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(GiveawayJoinButton)

    async def cog_unload(self) -> None:
        self.check_giveaways.cancel()
        try:
            self.bot.remove_dynamic_items(GiveawayJoinButton)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # ⏰ Tâche de clôture + hygiène
    # ------------------------------------------------------------------

    @tasks.loop(seconds=CHECK_INTERVAL_SECONDS)
    async def check_giveaways(self) -> None:
        try:
            expired = await get_all_expired_giveaways()
        except Exception:
            log.exception("[Giveaway] check_giveaways : échec lecture")
            expired = []

        for g in expired:
            gid = g["id"]
            if gid in self._ending:
                continue
            self._ending.add(gid)
            try:
                await close_giveaway(self.bot, gid)
            except Exception:
                log.exception("[Giveaway] Erreur clôture %s", gid)
            finally:
                self._ending.discard(gid)

        self._ticks += 1
        if self._ticks % HOUSEKEEPING_EVERY == 0:
            await self._housekeeping()

    async def _housekeeping(self) -> None:
        try:
            orphans = await purge_orphan_giveaways(ORPHAN_MAX_AGE)
            if orphans:
                log.info("[Giveaway] %d giveaway(s) jamais publié(s) supprimé(s)", orphans)
            expired_bl = await purge_expired_blacklist()
            if expired_bl:
                log.info("[Giveaway] %d entrée(s) de blacklist expirée(s) supprimée(s)", expired_bl)
        except Exception:
            log.exception("[Giveaway] Hygiène périodique échouée")

    @check_giveaways.before_loop
    async def _before_check(self) -> None:
        await self.bot.wait_until_ready()

    async def _close_giveaway(self, giveaway: dict) -> None:
        """Compatibilité (API dashboard) : délègue à la logique centrale."""
        await close_giveaway(self.bot, giveaway["id"])

    # ------------------------------------------------------------------
    # 🎉 Réactions — anciens giveaways uniquement (entry_mode="reaction")
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.user_id == self.bot.user.id:
            return
        if str(payload.emoji) != REACTION_EMOJI or not payload.guild_id:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        member = guild.get_member(payload.user_id)
        if member is None or member.bot:
            return

        giveaway = await get_giveaway_by_message(guild.id, payload.message_id)
        if giveaway is None or giveaway.get("entry_mode") != ENTRY_MODE_REACTION:
            return

        channel = guild.get_channel(payload.channel_id)
        end_time = _ensure_aware(giveaway["end_time"])
        if giveaway["ended"] or datetime.now(timezone.utc) >= end_time:
            if channel is not None:
                await _remove_reaction_safely(channel, payload.message_id, payload.emoji, member)
            return

        try:
            reason = await check_eligibility(member, giveaway, guild)
        except Exception:
            log.exception("[Giveaway] Erreur vérification participation")
            return

        if reason is not None:
            if channel is not None:
                await _remove_reaction_safely(channel, payload.message_id, payload.emoji, member)
            await _send_dm(member, error_container(
                f"Tu **ne peux pas** participer au giveaway **{giveaway['prize']}** :\n-# {reason}"
            ))
            return

        try:
            added = await add_participant(giveaway["id"], member.id)
        except Exception:
            log.exception("[Giveaway] Erreur add_participant")
            return

        if added:
            schedule_panel_refresh(guild, giveaway["id"])
            key = (giveaway["id"], member.id)
            if key not in self._dm_sent:
                self._dm_sent.add(key)
                await _send_dm(member, _build_participation_dm(guild, giveaway))

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.user_id == self.bot.user.id:
            return
        if str(payload.emoji) != REACTION_EMOJI or not payload.guild_id:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        giveaway = await get_giveaway_by_message(guild.id, payload.message_id)
        if giveaway is None or giveaway["ended"] or giveaway.get("entry_mode") != ENTRY_MODE_REACTION:
            return

        try:
            removed = await remove_participant(giveaway["id"], payload.user_id)
        except Exception:
            log.exception("[Giveaway] Erreur remove_participant")
            return

        if removed:
            # Plus de DM de retrait (audit n°3) : la réaction disparue suffit.
            schedule_panel_refresh(guild, giveaway["id"])


# ----------------------------------------------------
# 🔧 Setup
# ----------------------------------------------------

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GiveawayListener(bot))
