"""
views/eco/eco_style.py — Couleur commune des interfaces du système d'économie.
"""

from __future__ import annotations

import discord
from discord.ui import Container, LayoutView

from utils.container_universel import info_container as _info_container
from utils.container_universel import success_container as _success_container
from utils.system_colors import colour as _system_colour

ECO_COLOR = _system_colour("eco")  # #57F287 (cf. utils/system_colors.py)


def eco_container(*children, **kwargs) -> Container:
    kwargs.setdefault("accent_colour", ECO_COLOR)
    return Container(*children, **kwargs)


def tint(view: LayoutView, colour: discord.Colour = ECO_COLOR) -> LayoutView:
    """Met la barre éco sur les conteneurs d'une vue déjà construite."""
    for item in view.children:
        if isinstance(item, Container):
            item.accent_colour = colour
    return view


def success_container(message: str) -> LayoutView:
    return tint(_success_container(message))


def info_container(message: str) -> LayoutView:
    return tint(_info_container(message))