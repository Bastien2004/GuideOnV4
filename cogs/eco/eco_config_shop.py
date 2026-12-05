"""
cogs/eco/eco_config_shop.py — Commande /eco config_shop : habillage du catalogue /eco shop (admin).

Titre, description, couleur, image (Gold+). Les ARTICLES restent gérés par
/eco articles : les deux interfaces ne se mélangent pas.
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
from views.eco.config_shop_view import create_config_shop_view

log = logging.getLogger(__name__)


# ============================================================
# 🎨 Commande : /eco config_shop
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="config_shop", description="🎨 Personnalise la boutique (titre, description, couleur, image)")
async def eco_config_shop(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🔐 Vérification Administrateur.
    if not await check_admin(interaction, "personnaliser la **boutique**"):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_config_shop"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_config_shop")

    try:
        view = await create_config_shop_view(interaction.guild, interaction.user.id)
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        log.exception("[ECO_CONFIG_SHOP] Ouverture de l'interface échouée (guild=%s)", interaction.guild.id)
        await interaction.followup.send(view=error_container("Impossible d'ouvrir la personnalisation de la **boutique**."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_config_shop.error
async def eco_config_shop_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
