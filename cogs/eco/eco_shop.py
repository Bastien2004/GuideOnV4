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

from utils.container_universel import error_container, info_container
from utils.error_handler import handle_app_command_error
from views.eco.shop_view import build_shop_view

log = logging.getLogger(__name__)


# ============================================================
# 🛒 Commande : /eco shop
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="shop", description="🛒 Affiche la boutique du serveur")
async def eco_shop(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🧩 Catalogue (boutique vide : réponse visible uniquement par l'auteur).
    try:
        view = await build_shop_view(interaction.guild)
    except Exception:
        log.exception("[ECO_SHOP] Chargement de la boutique échoué (guild=%s)", interaction.guild.id)
        await interaction.response.send_message(view=error_container("Impossible d'afficher la **boutique**."), ephemeral=True)
        return
    if view is None:
        await interaction.response.send_message(
            view=info_container("La **boutique** est vide pour l'instant.\n-# ➥ Les administrateurs l'alimentent avec /eco articles."),
            ephemeral=True,
        )
        return

    # 🕒 Defer (public : tout le salon voit la boutique).
    try:
        await interaction.response.defer()
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_shop"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_shop")

    try:
        # Message public : les rôles mentionnés s'affichent sans notifier personne.
        view.message = await interaction.followup.send(view=view, allowed_mentions=discord.AllowedMentions.none(), wait=True)
    except Exception:
        log.exception("[ECO_SHOP] Envoi de la boutique échoué (guild=%s)", interaction.guild.id)
        await interaction.followup.send(view=error_container("Impossible d'afficher la **boutique**."))


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_shop.error
async def eco_shop_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
