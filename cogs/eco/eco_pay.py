"""
cogs/eco/eco_pay.py — Commande /eco pay <membre> <montant> [message].

Don d'argent entre membres, discret : récapitulatif éphémère avec bouton
« Confirmer » (cf. views/eco/pay_view.py), MP au receveur, log économie.
Désactivable par les admins dans /eco config.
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
from utils.managers.eco_manager import MAX_PAY_AMOUNT, PAY_MESSAGE_MAX, get_balance, load_eco_config, money
from views.eco.pay_view import EcoPayConfirmView

log = logging.getLogger(__name__)


# ============================================================
# 💸 Commande : /eco pay <membre> <montant> [message]
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="pay", description="💸 Fais un don d'argent à un membre")
@app_commands.describe(
    membre="Le membre qui reçoit le don",
    montant="Le montant à donner",
    message="Un petit mot joint au don (optionnel)",
)
async def eco_pay(
    interaction: discord.Interaction,
    membre: discord.Member,
    montant: app_commands.Range[int, 1, MAX_PAY_AMOUNT],
    message: Optional[app_commands.Range[str, 1, PAY_MESSAGE_MAX]] = None,
) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🕒 Defer (discret : visible uniquement par l'envoyeur).
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_pay"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_pay")

    async def refuse(text: str) -> None:
        await interaction.followup.send(view=error_container(text), ephemeral=True)

    try:
        cfg = await load_eco_config(interaction.guild.id)
        if not cfg.get("pay_enabled", True):
            await refuse("Les **dons** sont désactivés sur ce serveur.")
            return
        if membre.bot:
            await refuse("Tu ne peux pas faire de don à un **bot**.")
            return
        if membre.id == interaction.user.id:
            await refuse("Tu ne peux pas te faire un **don à toi-même**.")
            return

        balance = (await get_balance(interaction.guild.id, interaction.user.id))["balance"]
        if balance < montant:
            await refuse(f"Ton **solde** est insuffisant : tu as **{money(balance, cfg)}**.")
            return

        view = EcoPayConfirmView(
            guild=interaction.guild, sender=interaction.user, receiver=membre,
            amount=montant, balance=balance, cfg=cfg, message=message,
        )
        view.message = await interaction.followup.send(view=view, ephemeral=True, wait=True, allowed_mentions=discord.AllowedMentions.none())

    except Exception:
        log.exception("[ECO_PAY] Préparation du don échouée (guild=%s, user=%s)", interaction.guild.id, interaction.user.id)
        await refuse("Impossible de préparer le **don**.")


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_pay.error
async def eco_pay_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
