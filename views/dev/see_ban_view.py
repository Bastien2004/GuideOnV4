"""
views/dev/see_ban_view.py — /dev see_ban : les 10 derniers bannissements d'un serveur.

Lit le journal d'audit du serveur (action « Bannir un membre ») : membre
banni, auteur de la sanction, date et raison. Le bot doit avoir la
permission « Voir les logs du serveur » sur ce serveur.

Affichage seul (aucun bouton) : LayoutView simple, envoyé en éphémère au
développeur, sans ping (les mentions s'affichent mais ne notifient personne).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import discord
from discord.ui import LayoutView, Separator, TextDisplay

from utils.system_colors import system_container

# ============================================================
# 😂 Emojis
# ============================================================
EMOJI_BAN = "🔨"

BAN_LIMIT = 10
REASON_MAX = 80  # 10 bans × raison max : le message reste sous la limite Discord (4000 caractères)


# ============================================================
# 📥 Lecture du journal d'audit
# ============================================================

class SeeBanError(Exception):
    """Message prêt à afficher au développeur."""


@dataclass
class BanEntry:
    target_id: int
    target_name: Optional[str]
    author_id: Optional[int]
    author_name: Optional[str]
    author_is_bot: bool
    created_at: datetime
    reason: Optional[str]


def _name(user) -> Optional[str]:
    name = getattr(user, "name", None)
    return str(name) if name else None


async def fetch_last_bans(guild: discord.Guild, limit: int = BAN_LIMIT) -> list[BanEntry]:
    """Les `limit` derniers bannissements (le plus récent d'abord). Lève SeeBanError."""
    me = guild.me
    if me is None or not me.guild_permissions.view_audit_log:
        raise SeeBanError(
            "GuideOn n'a pas la permission **Voir les logs du serveur** sur ce serveur : "
            "impossible de lire les bannissements."
        )
    entries: list[BanEntry] = []
    try:
        async for e in guild.audit_logs(limit=limit, action=discord.AuditLogAction.ban):
            target, author = e.target, e.user
            entries.append(BanEntry(
                target_id=getattr(target, "id", 0) or 0,
                target_name=_name(target),
                author_id=getattr(author, "id", None),
                author_name=_name(author),
                author_is_bot=bool(getattr(author, "bot", False)),
                created_at=e.created_at,
                reason=e.reason,
            ))
    except discord.Forbidden:
        raise SeeBanError("Discord refuse l'accès au **journal d'audit** de ce serveur.") from None
    except discord.HTTPException:
        raise SeeBanError("Erreur Discord en lisant le **journal d'audit**. Réessaie dans un instant.") from None
    return entries


# ============================================================
# 🖼️ Affichage
# ============================================================

def _code(text: Optional[str], max_len: int = REASON_MAX) -> str:
    """Texte libre entre `…` : une ligne, sans accent grave, coupé si trop long."""
    clean = " ".join((text or "").replace("`", "ˋ").split())
    if len(clean) > max_len:
        clean = clean[: max_len - 1] + "…"
    return f"`{clean}`" if clean else "*Aucune*"


def _who(user_id: Optional[int], name: Optional[str]) -> str:
    if not user_id:
        return "*Inconnu*"
    label = f" · {_code(name, 40)}" if name else ""
    return f"<@{user_id}>{label} (`{user_id}`)"


def format_ban(index: int, ban: BanEntry) -> str:
    ts = int(ban.created_at.timestamp())
    author = _who(ban.author_id, ban.author_name)
    if ban.author_is_bot:
        author += " · 🤖 bot"
    return (
        f"**{index}.** `👤` **Membre** : {_who(ban.target_id, ban.target_name)}\n"
        f"`🛡️` **Par** : {author}\n"
        f"`🕒` **Quand** : <t:{ts}:f> (<t:{ts}:R>)\n"
        f"`📝` **Raison** : {_code(ban.reason)}"
    )


def build_see_ban_view(guild: discord.Guild, bans: list[BanEntry]) -> LayoutView:
    view = LayoutView(timeout=None)
    c = system_container("dev")
    c.add_item(TextDisplay(
        f"# {EMOJI_BAN} Derniers bannissements\n"
        f"-# {discord.utils.escape_markdown(guild.name)} (`{guild.id}`)"
    ))
    c.add_item(Separator())
    if not bans:
        c.add_item(TextDisplay("-# Aucun bannissement dans le journal d'audit (Discord le garde 45 jours)."))
        c.add_item(Separator())
    for i, ban in enumerate(bans, start=1):
        c.add_item(TextDisplay(format_ban(i, ban)))
        c.add_item(Separator())
    c.add_item(TextDisplay(
        f"-# {len(bans)} dernier(s) bannissement(s) · journal d'audit (45 jours max)\n"
        "-# GuideOn Studio"
    ))
    view.add_item(c)
    return view
