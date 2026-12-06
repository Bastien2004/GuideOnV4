"""
utils/boutique/gold_manager.py — Gestion système Gold+.
"""

from __future__ import annotations

import discord
from discord.ui import Button, LayoutView, Section, Separator, TextDisplay

from utils.managers.boutique_manager import is_gold_id
from utils.settings import settings
from utils.system_colors import system_container


# ============================================================
# 🔩  Fonctions utilitaires
# ============================================================

def is_gold(guild_id: int) -> bool:
    """True si le serveur possède l'abonnement Gold+."""
    return is_gold_id(guild_id)


async def send_gold_error(interaction: discord.Interaction) -> None:
    """Message d'erreur Gold+ »."""

    view = LayoutView(timeout=None)
    container = system_container("premium")

    container.add_item(TextDisplay("# ✨ Commande Premium — accès restreint"))
    container.add_item(TextDisplay("### 🔒 Fonctionnalité Gold+"))
    container.add_item(Separator())

    container.add_item(TextDisplay(
        "Cette fonctionnalité est réservée aux serveurs disposant de l'abonnement **Gold+**.\n"
        "Votre serveur ne possède pas encore cet accès."
    ))
    container.add_item(Separator())

    container.add_item(TextDisplay("### ✨ Avantages Gold+"))
    container.add_item(TextDisplay(
        "• 🚀 Limites étendues.\n"
        "• 🧠 Fonctionnalités avancées.\n"
        "• 🎯 Outils exclusifs.\n"
        "• 💬 Support prioritaire."
    ))
    container.add_item(Separator())

    boutique_btn = Button(
        label="Accéder à la boutique",
        style=discord.ButtonStyle.link,
        url=settings.shop_url,
        emoji="🛒",
    )
    container.add_item(Section(
        TextDisplay("## 🎁 Passez à Gold+ dès maintenant"),
        accessory=boutique_btn,
    ))
    container.add_item(Separator())

    container.add_item(TextDisplay(
        "-# 💡 Astuce : améliorez votre serveur avec des fonctionnalités premium"
    ))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)

    if not interaction.response.is_done():
        await interaction.response.send_message(view=view, ephemeral=True)
    else:
        await interaction.followup.send(view=view, ephemeral=True)