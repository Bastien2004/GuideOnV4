"""
views/eco/balance_view.py — Affichage du solde d'argent d'un membre.
"""

from __future__ import annotations

from typing import Optional

import discord
from discord.ui import LayoutView, Separator, TextDisplay

from utils.managers.eco_manager import DEFAULT_CONFIG, money
from views.eco.eco_style import eco_container


def build_balance_view(target: discord.abc.User, balance: dict, cfg: Optional[dict] = None, rank: Optional[int] = None) -> LayoutView:
    """Construction de l'interface du /eco balance."""

    cfg = cfg or DEFAULT_CONFIG

    view = LayoutView(timeout=None)
    container = eco_container()

    container.add_item(TextDisplay(f"# <:money:1558435137534959636> Solde de {target.mention}"))
    container.add_item(Separator())

    container.add_item(TextDisplay(f"# **{money(balance['balance'], cfg)}**"))
    # Pas de rang (solde à 0 ou classement masqué) : pas de bloc du tout.
    # Un TextDisplay vide est refusé par Discord (400) → /eco balance plantait.
    if rank:
        container.add_item(TextDisplay(f"## ➫ 🏆 {rank}{'er' if rank == 1 else 'e'} du classement"))
    
    container.add_item(Separator())
    container.add_item(TextDisplay("GuideOn Studio"))

    view.add_item(container)
    return view


# ======================================================
# ========== COMPAT COMMANDE : EcoBalanceView ==========
# ======================================================

class EcoBalanceView:
    @classmethod
    def create(cls, target: discord.abc.User, balance: dict, cfg: Optional[dict] = None,
               rank: Optional[int] = None) -> LayoutView:
        return build_balance_view(target, balance, cfg, rank)