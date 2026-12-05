"""
cogs/eco/eco_inv_admin.py — Commande /eco inv_admin <membre> : gère l'inventaire d'un membre (admin, privé).

Ajouter un article (offert), retirer un élément, réinitialiser l'inventaire.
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
from views.eco.inv_admin_view import create_inv_admin_view

log = logging.getLogger(__name__)


# ============================================================
# 🎒 Commande : /eco inv_admin <membre>
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="inv_admin", description="🎒 Gère l'inventaire d'un membre (ajouter, retirer, réinitialiser)")
@app_commands.describe(membre="Le membre dont tu veux gérer l'inventaire")
async def eco_inv_admin(interaction: discord.Interaction, membre: discord.Member) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🔐 Vérification Administrateur.
    if not await check_admin(interaction, "gérer l'**inventaire** d'un membre"):
        return

    # 🤖 Refus des bots (avant le defer : erreur privée immédiate).
    if membre.bot:
        await interaction.response.send_message(
            view=error_container("Les **bots** n'ont pas d'inventaire."), ephemeral=True)
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_inv_admin"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_inv_admin")

    try:
        view = await create_inv_admin_view(interaction.guild, membre, interaction.user.id)
        await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        log.exception("[ECO_INV_ADMIN] Ouverture de l'interface échouée (guild=%s, target=%s)", interaction.guild.id, membre.id)
        await interaction.followup.send(view=error_container("Impossible d'ouvrir l'**inventaire** de ce membre."), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_inv_admin.error
async def eco_inv_admin_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
