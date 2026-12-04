"""
cogs/exp/exp_leaderboard.py — Affiche le classement d'EXP du serveur.

Le classement est lu en SQL par paquets (trié EXP décroissante puis ID, donc
stable) : seuls les membres encore présents sont gardés, jusqu'à
LEADERBOARD_MAX. Avant : toutes les lignes étaient chargées et triées en
Python, et les membres partis occupaient des places.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands

from utils.botbancmd import verifier_ban_utilisateur
from utils.control_admin import verifier_commande
from utils.track_commande import tracker_commande

from utils.container_universel import error_container, info_container
from utils.error_handler import handle_app_command_error
from utils.managers.exp_manager import get_leaderboard, load_exp_config

from views.exp.leaderboard_view import ExpLeaderboardView

log = logging.getLogger(__name__)

LEADERBOARD_MAX = 100
BATCH_SIZE = 200
MAX_BATCHES = 10  # au pire 2 000 lignes lues si beaucoup de membres sont partis


async def collect_present_entries(guild: discord.Guild, *, limit: int = LEADERBOARD_MAX) -> list[tuple[int, int]]:
    """(user_id, total_exp) des membres encore présents, dans l'ordre du classement.

    Si la liste des membres du serveur n'est pas entièrement connue du bot,
    un membre absent du cache est gardé (mieux vaut l'afficher que le cacher à tort).
    """
    cache_complete = guild.chunked
    present: list[tuple[int, int]] = []
    for batch in range(MAX_BATCHES):
        rows = await get_leaderboard(guild.id, limit=BATCH_SIZE, offset=batch * BATCH_SIZE)
        for uid, exp in rows:
            if exp <= 0:
                continue
            if guild.get_member(uid) is None and cache_complete:
                continue
            present.append((uid, exp))
            if len(present) >= limit:
                return present
        if len(rows) < BATCH_SIZE:
            break
    return present


# ============================================================
# 🏆 Commande : /exp leaderboard
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="leaderboard", description="🏆 Affiche le classement EXP du serveur")
async def exp_leaderboard(interaction: discord.Interaction) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🔌 Système désactivé.
    if not (await load_exp_config(interaction.guild.id)).get("enabled", False):
        await interaction.response.send_message(
            view=error_container("Le système d'**EXP** est désactivé sur ce serveur."), ephemeral=True,
        )
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer()
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "exp_leaderboard"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "exp_leaderboard")

    # 🧩 Récupère le classement d'EXP.
    try:
        entries = await collect_present_entries(interaction.guild)

        if not entries:
            await interaction.followup.send(
                view=info_container("**Aucun membre** n'a encore gagné d'__EXP__ sur ce serveur."),
            )
            return

        view = ExpLeaderboardView(entries, guild=interaction.guild, owner_id=interaction.user.id, per_page=10)
        await interaction.followup.send(view=view)

    except Exception:
        log.exception("[EXP LEADERBOARD] Affichage du classement exp échoué (guild=%s)", interaction.guild.id)
        await interaction.followup.send(view=error_container("Impossible d'afficher le **classement** d'exp."))


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@exp_leaderboard.error
async def exp_leaderboard_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)