"""
cogs/commande/cmd_boutique.py — Accès premium du membre et du serveur, Gold+ inclus dans le VIP.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils.botbancmd import verifier_ban_utilisateur
from utils.control_admin import verifier_commande
from utils.error_handler import handle_app_command_error
from utils.track_commande import tracker_commande
from views.boutique.boutique_view import BoutiqueView

log = logging.getLogger(__name__)


# ============================================================
# 🛒 Commande principale : /boutique
# ============================================================

class Boutique(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.guild_only()
    @app_commands.checks.cooldown(1, 10)
    @app_commands.command(name="boutique", description="🛒 Ton VIP, le Gold+ de ce serveur et tes abonnements")
    async def boutique(self, interaction: discord.Interaction) -> None:

        # 🛡️ Vérification ban.
        if not await verifier_ban_utilisateur(interaction):
            return

        # 🕒 Defer.
        try:
            await interaction.response.defer(ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return

        # ⚙️ Vérification maintenance.
        if not await verifier_commande(interaction, "boutique_cmd"):
            return

        # 📊 Tracking.
        await tracker_commande(interaction, "boutique_cmd")

        # 💻 Envoi de l'interface.
        view = await BoutiqueView.create(bot=self.bot, guild=interaction.guild, member=interaction.user)
        await interaction.followup.send(view=view, ephemeral=True)

    # ============================================================
    # ❌ Gestion des erreurs
    # ============================================================

    @boutique.error
    async def boutique_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        await handle_app_command_error(interaction, error)


# ============================================================
# 🚀 Setup du Cog
# ============================================================

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Boutique(bot))
