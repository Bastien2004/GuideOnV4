"""
cogs/eco/eco_inventaire.py — Commande /eco inventaire [membre].
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands

from utils.botbancmd import verifier_ban_utilisateur
from utils.control_admin import verifier_commande
from utils.track_commande import tracker_commande

from utils.container_universel import error_container
from utils.error_handler import handle_app_command_error
from views.eco.inventory_view import build_inventory_view

log = logging.getLogger(__name__)


# ============================================================
# 🎒 Commande : /eco inventaire
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="inventaire", description="🎒 Affiche tes achats de la boutique")
async def eco_inventaire(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_inventaire"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_inventaire")

    try:
        view = await build_inventory_view(interaction.guild, interaction.user.id)
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        log.exception("[ECO_INVENTAIRE] Affichage échoué (guild=%s)", interaction.guild.id.id)
        await interaction.followup.send(view=error_container("Impossible d'afficher l'**inventaire**."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_inventaire.error
async def eco_inventaire_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)