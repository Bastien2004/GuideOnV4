"""
views/eco/balance_view.py — Affichage /eco balance [membre].
"""

from __future__ import annotations

from typing import Optional

import discord
from discord.ui import Container, LayoutView, Separator, TextDisplay

from utils.managers.eco_manager import DEFAULT_CONFIG, money


def build_balance_view(
    target: discord.abc.User, balance: dict, cfg: Optional[dict] = None, rank: Optional[int] = None
) -> LayoutView:
    """Construit l'interface du /eco balance.

    `rank` : position dans le classement (None = non classé ou classement masqué).
    """
    cfg = cfg or DEFAULT_CONFIG

    view = LayoutView(timeout=None)
    container = Container()

    container.add_item(TextDisplay(
        f"# <:money:1558435137534959636> Solde de {target.mention}"
    ))
    container.add_item(Separator())

    rank_line = f"\n-# 🏆 {rank}{'er' if rank == 1 else 'e'} du classement" if rank else ""
    container.add_item(TextDisplay(
        f"### 🧮 Solde actuel\n## **{money(balance['balance'], cfg)}**{rank_line}"
    ))

    container.add_item(Separator())
    container.add_item(TextDisplay(f"-# {cfg['currency_name']} · GuideOn Studio"))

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
