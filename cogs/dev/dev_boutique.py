"""
cogs/dev/dev_boutique.py — Suivi de la boutique GuideOn (accès, cadeaux, historique).
"""

from __future__ import annotations

import logging
import re
from typing import Optional

import discord
from discord import Interaction, app_commands

from utils.container_universel import error_container
from utils.control_admin import verifier_commande
from utils.error_handler import handle_app_command_error
from utils.managers import boutique_subscription_manager as subs
from utils.perm_check import has_grade_check
from utils.track_commande import tracker_commande
from views.dev.boutique_view import DevBoutiqueView, build_overview_view

log = logging.getLogger(__name__)


# ============================================================
# 🧭 Commande : /dev boutique
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 5)
@app_commands.command(name="boutique", description="🛒 [DEV] Accès premium : recherche, cadeaux, historique")
@app_commands.describe(id="ID d'un serveur ou d'un membre | vide = vue d'ensemble")
async def boutique(interaction: Interaction, id: Optional[str] = None) -> None:

    # 🔐 Vérification des permissions.
    if not await has_grade_check(interaction, "equipe_guideon.dev", "gérer la **boutique**"):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Activation commande.
    if not await verifier_commande(interaction, "dev_boutique"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "dev_boutique")

    bot = interaction.client
    if id is None:
        view = build_overview_view(bot, await subs.overview(), await subs.list_events(limit=8))
        return await interaction.followup.send(view=view, ephemeral=True)

    # 🔎 Serveur ou membre ?
    target_id = id.strip()
    if not re.fullmatch(r"[0-9]{15,20}", target_id):
        return await interaction.followup.send(
            view=error_container("`id` doit être un **identifiant Discord** (15 à 20 chiffres)."), ephemeral=True)

    guild = bot.get_guild(int(target_id))
    user = None
    if guild is None:
        try:
            user = bot.get_user(int(target_id)) or await bot.fetch_user(int(target_id))
        except discord.HTTPException:
            pass
    if guild is None and user is None and not await subs.list_subscriptions(either_id=target_id, active_only=False):
        return await interaction.followup.send(
            view=error_container("Aucun **serveur** avec GuideOn ni **membre** avec cet ID."), ephemeral=True)

    name = guild.name if guild else str(user) if user else "Serveur que GuideOn a quitté"
    view = DevBoutiqueView(bot=bot, requester_id=interaction.user.id, target_id=target_id,
                           is_user=user is not None, name=name)
    await interaction.followup.send(view=await view.load(), ephemeral=True)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@boutique.error
async def boutique_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
