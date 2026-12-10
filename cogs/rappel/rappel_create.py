"""
cogs/rappel/rappel_creer.py — Planifie un rappel personnel.
"""

from __future__ import annotations

import discord
from discord import app_commands

from utils.botbancmd import verifier_ban_utilisateur
from utils.container_universel import error_container
from utils.control_admin import verifier_commande
from utils.error_handler import handle_app_command_error
from utils.track_commande import tracker_commande

from views.rappel.creer_view import RappelCreerView


def member_can_write(member, channel) -> bool:
    """True si ce membre peut voir ET écrire dans ce salon (fil : écrire dans les fils)."""
    if channel is None or not hasattr(channel, "permissions_for") or not hasattr(member, "roles"):
        return False
    perms = channel.permissions_for(member)
    can_send = perms.send_messages_in_threads if isinstance(channel, discord.Thread) else perms.send_messages
    return bool(perms.view_channel and can_send)


# ============================================================
# ⏰ Commande : /rappel créer
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="create", description="⏰ Crée un rappel personnel")
async def rappel_create(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "rappel_create"):
        return

    # 🔒 Le rappel peut être posté dans ce salon (destination « salon », ou
    # secours si les MP sont fermés) : il faut que le membre puisse y écrire.
    # Sinon, n'importe qui pourrait faire poster son texte par le bot dans un
    # salon en lecture seule (annonces, règlement…).
    if not member_can_write(interaction.user, interaction.channel):
        await interaction.followup.send(
            view=error_container("Tu ne peux pas créer de rappel ici : tu n'as pas le droit d'**écrire** dans ce salon."),
            ephemeral=True,
        )
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "rappel_create")

    # 💻 Envoi de l'interface.
    view = RappelCreerView(user_id=interaction.user.id, guild_id=interaction.guild.id, channel_id=interaction.channel.id)
    await interaction.followup.send(view=view, ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@rappel_create.error
async def rappel_create_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)