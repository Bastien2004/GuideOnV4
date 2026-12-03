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
# 🎒 Commande : /eco inventaire [membre]
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="inventaire", description="🎒 Affiche tes achats de la boutique")
@app_commands.describe(membre="Le membre dont tu veux voir l'inventaire (toi par défaut)")
async def eco_inventaire(interaction: discord.Interaction, membre: Optional[discord.Member] = None) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🕒 Defer (visible uniquement par l'auteur).
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_inventaire"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_inventaire")

    target = membre or interaction.user
    if target.bot:
        await interaction.followup.send(view=error_container("Les **bots** n'ont pas d'inventaire."), ephemeral=True)
        return

    try:
        view = await build_inventory_view(interaction.guild, target, interaction.user.id)
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        log.exception("[ECO_INVENTAIRE] Affichage échoué (guild=%s, target=%s)", interaction.guild.id, target.id)
        await interaction.followup.send(view=error_container("Impossible d'afficher l'**inventaire**."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_inventaire.error
async def eco_inventaire_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
