"""
cogs/eco/eco_top.py — Commande /eco top : statistiques de l'économie du serveur (admin, privé).
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands

from utils.botbancmd import verifier_ban_utilisateur
from utils.control_admin import verifier_commande
from utils.track_commande import tracker_commande

from utils.container_universel import error_container
from utils.error_handler import handle_app_command_error
from utils.perm_admin import check_admin
from views.eco.top_view import create_top_view

log = logging.getLogger(__name__)


# ============================================================
# 📊 Commande : /eco top
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="top", description="📊 Statistiques de l'économie du serveur (admin)")
async def eco_top(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🔐 Vérification Administrateur.
    if not await check_admin(interaction, "voir les **statistiques** du système d'économie"):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_top"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_top")

    try:
        view = await create_top_view(interaction.guild, interaction.user.id)
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        
    except Exception:
        log.exception("[ECO_TOP] Ouverture de l'interface échouée (guild=%s)", interaction.guild.id)
        await interaction.followup.send(view=error_container("Impossible d'afficher les **statistiques**."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_top.error
async def eco_top_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)