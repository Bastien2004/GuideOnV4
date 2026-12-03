"""
cogs/eco/eco_articles.py — Commande /eco articles : gestion de la boutique (admin).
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
from views.eco.articles_view import create_articles_view, remember_view

log = logging.getLogger(__name__)


# ============================================================
# 🛒 Commande : /eco articles
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="articles", description="🛒 Gère les articles de la boutique")
async def eco_articles(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🔐 Vérification Administrateur.
    if not await check_admin(interaction, "gérer la **boutique**"):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_articles"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_articles")

    try:
        view = await create_articles_view(interaction.guild, interaction.user.id, interaction.client)
        message = await interaction.followup.send(view=view, ephemeral=True, wait=True,
                                                  allowed_mentions=discord.AllowedMentions.none())
        remember_view(message, view)
    except Exception:
        log.exception("[ECO_ARTICLES] Ouverture de l'interface échouée (guild=%s)", interaction.guild.id)
        await interaction.followup.send(view=error_container("Impossible d'ouvrir la gestion de la **boutique**."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_articles.error
async def eco_articles_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
