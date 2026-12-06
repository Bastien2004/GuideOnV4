"""
cogs/events/bienvenue_listener.py — Envoie les messages de bienvenue/départ.

  - Mentions : seul le nouveau membre peut être notifié (arrivée) ; jamais
    @everyone ni les rôles, même écrits dans le message ; les pseudos et le
    nom du serveur sont échappés (cf. utils/bienvenue_render.py).
  - Permissions : sans « Intégrer des liens », le format embed retombe sur le
    format texte ; sans « Joindre des fichiers », l'embed part sans l'image
    par défaut (au lieu d'échouer).
  - Vague d'arrivées / de départs (raid, purge) : au-delà de BURST_JOINS
    évènements en BURST_WINDOW secondes, les messages individuels sont
    suspendus ; un seul message récapitulatif est envoyé une fois le calme
    revenu (BURST_QUIET secondes sans évènement). Le salon n'est plus noyé
    et le bot ne bute plus sur les limites de Discord.
  - « Réparation » de la mention (ré-édition 5 s après l'envoi, pour que la
    mention d'un membre tout juste arrivé s'affiche) : uniquement à
    l'arrivée — au départ, le membre n'est plus là.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

import discord
from discord.ext import commands

from utils.bienvenue_render import (
    announcement_mentions,
    build_bienvenue_embed,
    custom_banner,
    build_bienvenue_view,
    render_template,
    resolve_image_url,
)
from utils.managers.bienvenue_manager import load_bienvenue_config

log = logging.getLogger(__name__)

REPAIR_MENTION_DELAY_SECONDS = 5.0

# Vague d'évènements : plus de BURST_JOINS en BURST_WINDOW secondes.
BURST_JOINS = 8
BURST_WINDOW = 20.0
BURST_QUIET = 60.0


# ============================================================
#  🧩 Class principale
# ============================================================

class BienvenueListener(commands.Cog):
    """Cog d'envoi des annonces d'arrivée/départ."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._mention_repair_tasks: set[asyncio.Task] = set()
        # (guild_id, kind) → horodatages récents ; et vagues en cours.
        self._recent: dict[tuple[int, str], deque] = {}
        self._bursts: dict[tuple[int, str], dict] = {}

    # ------------------------------------------------------------------
    # Vagues d'arrivées / de départs
    # ------------------------------------------------------------------

    def _in_burst(self, guild_id: int, kind: str) -> bool:
        """Enregistre l'évènement ; True si on est (ou entre) dans une vague."""
        key = (guild_id, kind)
        now = time.monotonic()
        burst = self._bursts.get(key)
        if burst is not None:
            burst["count"] += 1
            burst["last"] = now
            return True
        recent = self._recent.setdefault(key, deque())
        recent.append(now)
        while recent and now - recent[0] > BURST_WINDOW:
            recent.popleft()
        if len(recent) > BURST_JOINS:
            self._bursts[key] = {"count": 1, "start": recent[0], "last": now, "task": None}
            recent.clear()
            return True
        return False

    def _start_burst_watch(self, guild: discord.Guild, kind: str, channel_id: int | None) -> None:
        burst = self._bursts.get((guild.id, kind))
        if burst is not None and burst["task"] is None:
            burst["task"] = asyncio.create_task(self._end_burst(guild, kind, channel_id))

    async def _end_burst(self, guild: discord.Guild, kind: str, channel_id: int | None) -> None:
        key = (guild.id, kind)
        while True:
            burst = self._bursts.get(key)
            if burst is None:
                return
            wait = BURST_QUIET - (time.monotonic() - burst["last"])
            if wait <= 0:
                break
            await asyncio.sleep(wait)
        burst = self._bursts.pop(key)
        duration = max(1, int(burst["last"] - burst["start"]))
        log.info("[BIENVENUE_LISTENER] Vague de %s terminée (guild=%s) : %d évènement(s) suspendus",
                 kind, guild.id, burst["count"])
        channel = await self._resolve_channel(guild, channel_id, kind)
        if channel is None:
            return
        what = "arrivées" if kind == "arrivée" else "départs"
        text = (
            f"🚨 **Vague de {what}** : **{burst['count']}** membre(s) en environ {duration} s, en plus des "
            f"précédents.\n-# Les messages individuels ont été suspendus pendant ce temps pour ne pas inonder le salon."
        )
        try:
            await channel.send(view=build_bienvenue_view(text, kind="arrivee" if kind == "arrivée" else "depart"),
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("[BIENVENUE_LISTENER] Récapitulatif de vague impossible (guild=%s)", guild.id)

    # ------------------------------------------------------------------
    # Envoi
    # ------------------------------------------------------------------

    async def _resolve_channel(self, guild: discord.Guild, channel_id: int | None, kind: str):
        if not channel_id:
            log.debug("[LISTENER BIENVENUE] %s ignoré (pas de salon configuré) guild=%s", kind, guild.id)
            return None
        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if not isinstance(channel, discord.TextChannel):
            log.warning("[BIENVENUE_LISTENER] Salon %s introuvable/invalide pour %s (guild=%s)", channel_id, kind, guild.id)
            return None
        me = guild.me
        if me is not None:
            perms = channel.permissions_for(me)
            if not (perms.send_messages and perms.view_channel):
                log.warning("[BIENVENUE_LISTENER] Permissions insuffisantes dans #%s pour %s (guild=%s)", channel.name, kind, guild.id)
                return None
        return channel

    async def _send_announcement(self, member: discord.Member, *, channel_id: int | None, template: str, kind: str, format_: str, image_url: str | None) -> None:
        """Envoie le message d'arrivée ou de départ dans le salon configuré."""

        guild = member.guild
        if self._in_burst(guild.id, kind):
            self._start_burst_watch(guild, kind, channel_id)
            return

        channel = await self._resolve_channel(guild, channel_id, kind)
        if channel is None:
            return

        arrival = kind == "arrivée"
        rendered = render_template(template, member=member, guild=guild)
        embed_kind = "arrivee" if arrival else "depart"
        mentions = announcement_mentions(member, arrival=arrival)

        perms = channel.permissions_for(guild.me) if guild.me is not None else None
        can_embed = perms is None or perms.embed_links
        can_attach = perms is None or perms.attach_files
        if format_ != "text" and not can_embed:
            log.warning("[BIENVENUE_LISTENER] Pas de « Intégrer des liens » dans #%s : format texte utilisé (guild=%s)",
                        channel.name, guild.id)
            format_ = "text"

        try:
            if format_ == "text":
                view = build_bienvenue_view(rendered, kind=embed_kind)
                sent = await channel.send(view=view, allowed_mentions=mentions)
                if arrival:
                    self._schedule_mention_repair(sent, view=view)
            else:
                resolved_image = resolve_image_url(guild.id, image_url)
                banner = await custom_banner(resolved_image, can_attach=can_attach)
                embed, file = build_bienvenue_embed(rendered, kind=embed_kind, custom_image_url=resolved_image,
                                                    default_image=can_attach, banner=banner)
                if file is not None:
                    sent = await channel.send(embed=embed, file=file, allowed_mentions=mentions)
                else:
                    sent = await channel.send(embed=embed, allowed_mentions=mentions)
                if arrival:
                    self._schedule_mention_repair(sent, embed=embed)

        except discord.Forbidden:
            log.warning("[BIENVENUE_LISTENER] Forbidden en envoyant %s dans #%s (guild=%s)", kind, channel.name, guild.id)

        except discord.HTTPException:
            log.exception("[BIENVENUE_LISTENER] Erreur HTTP en envoyant %s (guild=%s)", kind, guild.id)

    def _schedule_mention_repair(self, message: discord.Message, *, view: discord.ui.LayoutView | None = None, embed: discord.Embed | None = None) -> None:
        """Programme la ré-édition de réparation."""
        task = asyncio.create_task(self._repair_mention(message, view=view, embed=embed))
        self._mention_repair_tasks.add(task)
        task.add_done_callback(self._mention_repair_tasks.discard)

    async def _repair_mention(self, message: discord.Message, *, view: discord.ui.LayoutView | None = None, embed: discord.Embed | None = None) -> None:
        await asyncio.sleep(REPAIR_MENTION_DELAY_SECONDS)
        try:
            if view is not None:
                await message.edit(view=view, allowed_mentions=discord.AllowedMentions.none())
            elif embed is not None:
                await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            log.debug("[BIENVENUE_LISTENER] Ré-édition de réparation de mention impossible (message %s).", message.id)


# ============================================================
#  💻 Listener
# ============================================================

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return

        cfg = await load_bienvenue_config(member.guild.id)
        if not cfg.get("system_active") or not cfg.get("arrive_active"):
            return

        await self._send_announcement(
            member,
            channel_id=cfg.get("arrive_channel_id"),
            template=cfg.get("arrive_message", ""),
            kind="arrivée",
            format_=cfg.get("arrive_format", "embed"),
            image_url=cfg.get("arrive_image_url"),
        )

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return

        cfg = await load_bienvenue_config(member.guild.id)
        if not cfg.get("system_active") or not cfg.get("depart_active"):
            return

        await self._send_announcement(
            member,
            channel_id=cfg.get("depart_channel_id"),
            template=cfg.get("depart_message", ""),
            kind="départ",
            format_=cfg.get("depart_format", "embed"),
            image_url=cfg.get("depart_image_url"),
        )


# ============================================================
#  💻 Setup BOT
# ============================================================

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BienvenueListener(bot))
