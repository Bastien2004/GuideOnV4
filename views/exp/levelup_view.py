"""
views/exp/levelup_view.py — Annonce de passage de niveau.
"""

from __future__ import annotations

import discord
from discord.ui import LayoutView, Section, Separator, TextDisplay, Thumbnail
from utils.system_colors import system_container


def _avatar_url(member: discord.Member) -> str:
    avatar = member.display_avatar
    return avatar.replace(size=256, format="gif" if avatar.is_animated() else "png").url


def build_levelup_view(member: discord.Member, new_level: int, tier: str, *, tier_changed: bool = False) -> LayoutView:
    """Construit l'annonce de level-up avec avatar."""

    view = LayoutView(timeout=None)
    container = system_container("exp")

    header = "## 🏔️ Nouveau palier atteint !" if tier_changed else "## 🎉 Level Up !"
    
    if tier_changed:
        body = (
            f"{member.mention} passe au **niveau {new_level}** et rejoint "
            f"désormais le rang **{tier}** !"
        )
    else:
        body = f"{member.mention} passe au **niveau {new_level}** — {tier} !"

    section = Section(
        TextDisplay(f"{header}\n\n{body}"),
        accessory=Thumbnail(_avatar_url(member))
    )
    
    container.add_item(section)
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view