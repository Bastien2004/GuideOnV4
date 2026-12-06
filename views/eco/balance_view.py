"""
views/eco/balance_view.py — Affichage du solde d'argent d'un membre.
"""

from __future__ import annotations

from typing import Optional

import discord
from discord.ui import LayoutView, Separator, TextDisplay

from utils.managers.eco_manager import DEFAULT_CONFIG, money
from views.eco.eco_style import eco_container


# ============================================================
# 🧩 Interface du /eco balance
# ============================================================

def build_balance_view(target: discord.abc.User, balance: dict, cfg: Optional[dict] = None, rank: Optional[int] = None) -> LayoutView:
    """Construction de l'interface du /eco balance."""

    cfg = cfg or DEFAULT_CONFIG

    view = LayoutView(timeout=None)
    container = eco_container()

    container.add_item(TextDisplay(f"# <:money:1558435137534959636> Solde de {target.mention}"))
    container.add_item(Separator())

    container.add_item(TextDisplay(f"### ➫ **{money(balance['balance'], cfg)}**"))

    container.add_item(Separator())
    container.add_item(TextDisplay("GuideOn Studio"))

    view.add_item(container)
    return view


# ============================================================
# 💻 Commande
# ============================================================

class EcoBalanceView:
    @classmethod
    def create(cls, target: discord.abc.User, balance: dict, cfg: Optional[dict] = None, rank: Optional[int] = None) -> LayoutView:
        return build_balance_view(target, balance, cfg, rank)