"""
cogs/dev/dev_see_ban.py — /dev see_ban <id serveur> : les 10 derniers bannissements d'un serveur.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands, Interaction

from utils.control_admin import verifier_commande
from utils.track_commande import tracker_commande

from utils.container_universel import error_container
from utils.error_handler import handle_app_command_error
from utils.perm_check import has_grade_check

from views.dev.see_ban_view import SeeBanError, build_see_ban_view, fetch_last_bans

log = logging.getLogger(__name__)


# ============================================================
# 🧭 Commande : /dev see_ban
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="see_ban", description="🔨 [DEV] Les 10 derniers bannissements d'un serveur")
@app_commands.describe(id_serveur="ID du serveur cible")
async def see_ban(interaction: Interaction, id_serveur: str) -> None:

    # 🔐 Vérification des permissions.
    if not await has_grade_check(interaction, "equipe_guideon.dev", "voir les **bannissements** d'un serveur"):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Activation commande.
    if not await verifier_commande(interaction, "dev_see_ban"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "dev_see_ban")

    # 🔎 Vérification de l'ID.
    try:
        guild_id = int(id_serveur.strip())
    except ValueError:
        return await interaction.followup.send(
            view=error_container("`id_serveur` doit être un **identifiant numérique**."),
            ephemeral=True,
        )

    guild = interaction.client.get_guild(guild_id)
    if guild is None:
        return await interaction.followup.send(
            view=error_container("GuideOn n'est présent sur **aucun serveur** avec cet ID."),
            ephemeral=True,
        )

    # 📥 Lecture du journal d'audit.
    try:
        bans = await fetch_last_bans(guild)
    except SeeBanError as exc:
        return await interaction.followup.send(view=error_container(str(exc)), ephemeral=True)

    # 🚀 Envoi (sans ping).
    await interaction.followup.send(
        view=build_see_ban_view(guild, bans),
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@see_ban.error
async def see_ban_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
