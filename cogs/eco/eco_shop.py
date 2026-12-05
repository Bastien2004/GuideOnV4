"""
cogs/eco/eco_shop.py — Commande /eco shop : catalogue public de la boutique.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands

from utils.botbancmd import verifier_ban_utilisateur
from utils.control_admin import verifier_commande
from utils.track_commande import tracker_commande

from utils.container_universel import error_container
from views.eco.eco_style import info_container
from utils.error_handler import handle_app_command_error
from views.eco.shop_view import build_shop_view

log = logging.getLogger(__name__)


# ============================================================
# 🛒 Commande : /eco shop
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="shop", description="🛒 Ouvre la boutique du serveur")
async def eco_shop(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🕒 Defer (privé : la boutique ne s'affiche que pour ce membre).
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_shop"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_shop")

    try:
        view = await build_shop_view(interaction.guild, interaction.user)
        if view is None:
            await interaction.followup.send(
                view=info_container("La **boutique** est vide pour l'instant.\n-# ➥ Les administrateurs l'alimentent avec /eco articles."),
                ephemeral=True,
            )
            return
        view.message = await interaction.followup.send(
            view=view, files=view.files(), ephemeral=True, wait=True, allowed_mentions=discord.AllowedMentions.none()
        )
    except Exception:
        log.exception("[ECO_SHOP] Affichage de la boutique échoué (guild=%s)", interaction.guild.id)
        await interaction.followup.send(view=error_container("Impossible d'afficher la **boutique**."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_shop.error
async def eco_shop_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
