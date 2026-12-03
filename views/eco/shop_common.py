"""
views/eco/shop_common.py — Affichage commun des articles de la boutique
(/eco shop, /eco articles, /eco inventaire).
"""

from __future__ import annotations

from typing import Optional

import discord

from utils.managers.eco_manager import money
from utils.managers.eco_shop_manager import BOOST_TARGETS, TYPE_LABELS, format_item_duration


def safe_text(text: Optional[str]) -> str:
    """Texte saisi par un admin : markdown et mentions neutralisés."""
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text or ""))


def item_title(item: dict, *, name_key: str = "name", emoji_key: str = "emoji") -> str:
    name = safe_text(item[name_key])
    emoji = item.get(emoji_key)
    return f"{emoji} **{name}**" if emoji else f"**{name}**"


def role_text(guild: Optional[discord.Guild], role_id: Optional[int]) -> str:
    if not role_id:
        return "`Non choisi`"
    if guild is not None and guild.get_role(role_id) is None:
        return f"`Rôle supprimé ({role_id})`"
    return f"<@&{role_id}>"


def item_effect(item: dict, guild: Optional[discord.Guild]) -> str:
    """Ce que donne l'article : '🎭 Rôle @VIP', '⏳ Rôle @VIP pendant 7j', '🚀 Daily x2 pendant 3j'…"""
    t = item["type"]
    label, emoji = TYPE_LABELS.get(t, (t, "•"))
    if t == "role":
        return f"{emoji} Rôle {role_text(guild, item.get('role_id'))}"
    if t == "temp_role":
        return f"{emoji} Rôle {role_text(guild, item.get('role_id'))} pendant **{format_item_duration(item.get('duration_seconds'))}**"
    if t == "boost":
        return f"{emoji} {boost_label(item.get('boost_target'))} **x{item.get('multiplier') or '?'}** pendant **{format_item_duration(item.get('duration_seconds'))}**"
    return f"{emoji} Objet {'utilisable' if item.get('usable') else 'de collection'}"


def boost_label(target: Optional[str]) -> str:
    """'Boost Daily', 'Boost EXP'…"""
    label = BOOST_TARGETS.get(target or "daily", (target or "?",))[0]
    return f"Boost {label}"


def item_conditions(item: dict) -> list[str]:
    parts = []
    if item.get("stock") is not None:
        parts.append("**Épuisé**" if item["stock"] <= 0 else f"Stock : **{item['stock']}**")
    if item.get("per_member_limit") is not None:
        parts.append(f"Max **{item['per_member_limit']}** par membre")
    if item.get("required_role_id"):
        parts.append(f"Réservé à <@&{item['required_role_id']}>")
    return parts


def shop_line(item: dict, cfg: dict, guild: Optional[discord.Guild]) -> str:
    """Bloc d'un article dans le catalogue."""
    lines = [f"{item_title(item)} — **{money(item['price'], cfg)}**"]
    details = " · ".join([item_effect(item, guild), *item_conditions(item)])
    lines.append(f"-# {details}")
    if item.get("description"):
        lines.append(f"-# {safe_text(item['description'])}")
    return "\n".join(lines)
