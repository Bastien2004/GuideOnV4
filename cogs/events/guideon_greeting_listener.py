"""
cogs/events/guideon_greeting_listener.py — Le bot répond « coucou » avec la mascotte.

Quand un membre dit bonjour/coucou/salut à GuideOn, le bot poste l'emoji de
la mascotte en message normal dans le salon (Paul, 2026-12 — avant : réaction).
Anti-spam : 1 message max par membre toutes les COOLDOWN_SECONDS, et par
salon toutes les CHANNEL_COOLDOWN_SECONDS (plusieurs « salut GuideOn » d'affilée
dans un salon = un seul coucou).
"""

from __future__ import annotations

import logging
import re
import time

import discord
from discord.ext import commands

log = logging.getLogger(__name__)

# ============================================================
# 😂 Emojis
# ============================================================

EMOJI_COUCOU: str | None = "<:guideon_coucou:1579586910366466139>"
COOLDOWN_SECONDS = 30           # par membre
CHANNEL_COOLDOWN_SECONDS = 10   # par salon

# ============================================================
# 🔎 Détection
# ============================================================
_GREETING = re.compile(r"(?<!\w)(?:bonjou+r+|coucou+|salu+t+)(?!\w)", re.IGNORECASE)
_GUIDEON = re.compile(r"(?<!\w)guide[\s\-]?on(?!\w)", re.IGNORECASE)


def is_greeting_to_guideon(content: str | None, bot_id: int | None = None) -> bool:
    """True si le message contient une salutation ET s'adresse à GuideOn."""
    if not content or not _GREETING.search(content):
        return False
    if _GUIDEON.search(content):
        return True
    return bot_id is not None and (f"<@{bot_id}>" in content or f"<@!{bot_id}>" in content)


# ============================================================
# 🧩 Class principale
# ============================================================

class GuideOnGreetingListener(commands.Cog):
    """Poste la mascotte quand on dit bonjour à GuideOn."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._last: dict[int, float] = {}          # user_id -> dernier coucou
        self._last_channel: dict[int, float] = {}  # channel_id -> dernier coucou

    @staticmethod
    def _recent(stamps: dict[int, float], key: int, delay: float, now: float) -> bool:
        last = stamps.get(key)
        return last is not None and now - last < delay

    def _on_cooldown(self, user_id: int, channel_id: int) -> bool:
        """True si ce membre OU ce salon a eu un coucou trop récemment ; sinon note l'heure."""
        now = time.monotonic()
        if (self._recent(self._last, user_id, COOLDOWN_SECONDS, now)
                or self._recent(self._last_channel, channel_id, CHANNEL_COOLDOWN_SECONDS, now)):
            return True
        self._last[user_id] = now
        self._last_channel[channel_id] = now
        if len(self._last) > 5000:
            self._last = {k: t for k, t in self._last.items() if now - t < COOLDOWN_SECONDS}
        if len(self._last_channel) > 5000:
            self._last_channel = {k: t for k, t in self._last_channel.items() if now - t < CHANNEL_COOLDOWN_SECONDS}
        return False

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not EMOJI_COUCOU or message.author.bot or message.guild is None:
            return
        bot_id = self.bot.user.id if self.bot.user else None
        if not is_greeting_to_guideon(message.content, bot_id):
            return
        if self._on_cooldown(message.author.id, message.channel.id):
            return
        try:
            await message.channel.send(EMOJI_COUCOU, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            pass  # pas la permission d'écrire dans ce salon
        except discord.HTTPException:
            log.warning("[GUIDEON_COUCOU] Envoi impossible (guild=%s, salon=%s) — emoji %s valide ?",
                        message.guild.id, message.channel.id, EMOJI_COUCOU)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GuideOnGreetingListener(bot))