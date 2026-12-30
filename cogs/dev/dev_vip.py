"""
cogs/dev/dev_vip.py — Gère le grade VIP.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands, Interaction

from utils.control_admin import verifier_commande
from utils.track_commande import tracker_commande

from utils.container_universel import success_container, warning_container
from utils.error_handler import handle_app_command_error
from utils.boutique.effects import schedule_effects
from utils.managers import boutique_subscription_manager as subs
from utils.managers.boutique_manager import is_vip_id
from utils.db.models.boutique import ShopRole
from utils.perm_check import has_grade_check

log = logging.getLogger(__name__)


# ============================================================
# 🧭 Commande : /dev vip
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="vip", description="✨ [DEV] Gère le statut VIP d'un utilisateur")
@app_commands.describe(membre="Membre ou ID (même s'il n'est pas sur ce serveur)")
async def vip(interaction: Interaction, membre: discord.User) -> None:

    # 🔐 Vérification des permissions.
    if not await has_grade_check(interaction, "equipe_guideon.dev", "gérer le **statut VIP** d'un utilisateur"):
        return
    
    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Activation commande.
    if not await verifier_commande(interaction, "dev_vip"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "dev_vip")

    if membre.bot:
        return await interaction.followup.send(
            view=warning_container("Un **bot** ne peut pas être VIP."), ephemeral=True)

    # ✨ Cadeau de l'équipe : retiré s'il existe, donné sinon. Un abonnement payé n'est jamais touché ici.
    changes = await subs.close_target(ShopRole.VIP, membre.id, "Retiré par l'équipe",
                                      sources=subs.TEAM_SOURCES, actor_id=interaction.user.id)
    if changes:
        schedule_effects(interaction.client, changes)
        log.info("[DEV_VIP] VIP retiré pour %s (%d) | demandé par %d", membre.display_name, membre.id, interaction.user.id)
        reste = "\n-# Il **reste VIP** grâce à son abonnement payé." if is_vip_id(membre.id) else ""
        return await interaction.followup.send(
            view=success_container(f"VIP offert **retiré** pour **{membre.display_name}** (<@{membre.id}>).{reste}"),
            ephemeral=True,
        )

    if is_vip_id(membre.id):
        return await interaction.followup.send(
            view=warning_container(
                f"<@{membre.id}> est déjà VIP grâce à un **abonnement payé**.\n"
                f"-# Pour le gérer : `/dev boutique id:{membre.id}`"),
            ephemeral=True,
        )

    changes = await subs.open_subscription(ShopRole.VIP, membre.id, subs.SOURCE_MANUAL,
                                           payer_id=membre.id, actor_id=interaction.user.id)
    schedule_effects(interaction.client, changes)
    log.info(
        "[DEV_VIP] VIP activé pour %s (%d) | demandé par %d",
        membre.display_name, membre.id, interaction.user.id,
    )
    await interaction.followup.send(
        view=success_container(f"VIP **activé** pour **{membre.display_name}** (<@{membre.id}>).\n"
                               "-# Sans date de fin. Pour une durée limitée : `/dev boutique`."),
        ephemeral=True,
    )


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@vip.error
async def vip_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)