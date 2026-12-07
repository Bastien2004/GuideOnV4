"""
cogs/events/guideon_greeting_listener.py — Le bot répond « coucou » en réaction.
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
COOLDOWN_SECONDS = 30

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
    """Réagit avec la mascotte quand on dit bonjour à GuideOn."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._last: dict[int, float] = {}

    def _on_cooldown(self, user_id: int) -> bool:
        now = time.monotonic()
        last = self._last.get(user_id)
        if last is not None and now - last < COOLDOWN_SECONDS:
            return True
        self._last[user_id] = now
        if len(self._last) > 5000:
            self._last = {uid: t for uid, t in self._last.items() if now - t < COOLDOWN_SECONDS}
        return False

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not EMOJI_COUCOU or message.author.bot or message.guild is None:
            return
        bot_id = self.bot.user.id if self.bot.user else None
        if not is_greeting_to_guideon(message.content, bot_id):
            return
        if self._on_cooldown(message.author.id):
            return
        try:
            await message.add_reaction(EMOJI_COUCOU)
        except discord.Forbidden:
            pass  # pas la permission d'ajouter des réactions dans ce salon
        except discord.HTTPException:
            log.warning("[GUIDEON_COUCOU] Réaction impossible (guild=%s, salon=%s) — emoji %s valide ?",
                        message.guild.id, message.channel.id, EMOJI_COUCOU)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GuideOnGreetingListener(bot))