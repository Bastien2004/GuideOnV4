"""
cogs/eco/eco_drop.py — Commande /eco drop : lance un drop dans un salon (admin).

Récompense au choix : argent, un article de /eco articles, des invitations
bonus (système d'invitations) ou de l'EXP (système d'EXP). Le premier qui
clique sur « Récupérer » gagne, ou les N premiers avec `gagnants`. Le drop
se ferme à la fin de la durée (cf. cogs/events/eco_drop_listener.py).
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
from views.eco.eco_style import success_container
from utils.error_handler import handle_app_command_error
from utils.managers import eco_drop_manager as drops
from utils.managers.eco_log_manager import log_drop
from utils.managers.eco_manager import load_eco_config
from utils.perm_admin import check_admin
from views.eco.drop_view import build_drop_view, reward_label

log = logging.getLogger(__name__)

REWARD_CHOICES = [
    app_commands.Choice(name="💰 Argent", value="money"),
    app_commands.Choice(name="📦 Article de la boutique", value="item"),
    app_commands.Choice(name="🎟️ Invitations bonus", value="invites"),
    app_commands.Choice(name="✨ EXP bonus", value="exp"),
]
MAX_AMOUNT = {"money": drops.MAX_MONEY, "invites": drops.MAX_INVITES, "exp": drops.MAX_EXP}


async def _article_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    from utils.managers.eco_shop_manager import item_problem, list_items
    if interaction.guild is None:
        return []
    current = (current or "").lower()
    items = [i for i in await list_items(interaction.guild.id) if not item_problem(i)]
    return [
        app_commands.Choice(name=i["name"][:100], value=str(i["id"]))
        for i in items if current in i["name"].lower()
    ][:25]


async def validate_drop(guild: discord.Guild, kind: str, amount: Optional[int], article: Optional[str],
                        channel) -> tuple[Optional[str], Optional[dict]]:
    """(erreur, article) — erreur None si le drop peut être lancé."""
    item = None
    if kind == "item":
        from utils.managers.eco_shop_manager import get_item, item_problem
        try:
            item = await get_item(guild.id, int(article)) if article else None
        except ValueError:
            item = None
        if item is None:
            return "Choisis un **article** de la boutique dans la liste (option `article`).", None
        if item_problem(item):
            return "Cet article est **incomplet** : termine-le dans /eco articles.", None
    else:
        maximum = MAX_AMOUNT[kind]
        if amount is None or amount < 1 or amount > maximum:
            return f"Indique un **montant** entre 1 et {maximum:,} (option `montant`).".replace(",", " "), None
    if kind == "exp":
        from utils.managers.exp_manager import load_exp_config
        if not (await load_exp_config(guild.id)).get("enabled"):
            return "Le système d'**EXP** est désactivé : active-le dans /exp config.", None
    if kind == "invites":
        from utils.managers.invite_manager import load_invite_config
        if not (await load_invite_config(guild.id)).get("enabled"):
            return "Le système d'**invitations** est désactivé : active-le dans /invite config.", None
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return "Le drop doit être lancé dans un **salon textuel**.", None
    me = guild.me
    if me is not None:
        perms = channel.permissions_for(me)
        can_send = perms.send_messages_in_threads if isinstance(channel, discord.Thread) else perms.send_messages
        if not (perms.view_channel and can_send):
            return f"Je n'ai pas la permission d'écrire dans {channel.mention}.", None
    if await drops.count_open(guild.id) >= drops.MAX_OPEN_DROPS:
        return f"Il y a déjà **{drops.MAX_OPEN_DROPS} drops** en cours sur ce serveur : attends qu'un drop se termine.", None
    return None, item


# ============================================================
# 🎉 Commande : /eco drop
# ============================================================

@app_commands.guild_only()
@app_commands.checks.cooldown(1, 10)
@app_commands.command(name="drop", description="🎉 Lance un drop : le premier à cliquer gagne la récompense")
@app_commands.describe(
    recompense="Ce que gagne le membre",
    montant="Argent, nombre d'invitations ou d'EXP (pas pour un article)",
    article="Article de la boutique à gagner (récompense « Article »)",
    gagnants="Nombre de gagnants : les N premiers à cliquer (1 par défaut, 20 max)",
    duree="Durée du drop en minutes (10 par défaut, 1440 max)",
    salon="Salon du drop (celui-ci par défaut)",
)
@app_commands.choices(recompense=REWARD_CHOICES)
@app_commands.autocomplete(article=_article_autocomplete)
async def eco_drop(
    interaction: discord.Interaction,
    recompense: app_commands.Choice[str],
    montant: Optional[app_commands.Range[int, 1, 1_000_000_000]] = None,
    article: Optional[str] = None,
    gagnants: Optional[app_commands.Range[int, 1, 20]] = 1,
    duree: Optional[app_commands.Range[int, 1, 1440]] = 10,
    salon: Optional[discord.TextChannel] = None,
) -> None:

    # 🛡️ Vérification ban utilisateur.
    if not await verifier_ban_utilisateur(interaction):
        return

    # 🔐 Vérification Administrateur.
    if not await check_admin(interaction, "lancer un **drop**"):
        return

    # 🕒 Defer.
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        return

    # ⚙️ Vérification maintenance.
    if not await verifier_commande(interaction, "eco_drop"):
        return

    # 📊 Tracking.
    await tracker_commande(interaction, "eco_drop")

    guild = interaction.guild
    channel = salon or interaction.channel
    kind = recompense.value
    error, item = await validate_drop(guild, kind, montant, article, channel)
    if error:
        await interaction.followup.send(view=error_container(error), ephemeral=True)
        return

    drop = None
    try:
        drop = await drops.create_drop(
            guild.id, channel.id, interaction.user.id, reward_type=kind,
            amount=montant if kind != "item" else None, item=item,
            winners_max=gagnants or 1, duration_minutes=duree or 10,
        )
        cfg = await load_eco_config(guild.id)
        message = await channel.send(view=build_drop_view(drop, cfg, []), allowed_mentions=discord.AllowedMentions.none())
        await drops.set_message(drop["id"], message.id)
    except discord.HTTPException:
        if drop is not None:
            await drops.end_drop(drop["id"], "send_failed")
        await interaction.followup.send(view=error_container(f"Impossible d'envoyer le drop dans {channel.mention}."), ephemeral=True)
        return
    except Exception:
        log.exception("[ECO_DROP] Lancement du drop échoué (guild=%s)", guild.id)
        if drop is not None:
            await drops.end_drop(drop["id"], "send_failed")
        await interaction.followup.send(view=error_container("Impossible de lancer le **drop**."), ephemeral=True)
        return

    label = reward_label(drop, cfg)
    await interaction.followup.send(view=success_container(
        f"Drop lancé dans {channel.mention} : {label} · {drop['winners_max']} gagnant(s) · "
        f"fin <t:{int(drop['expires_at'].timestamp())}:R>."
    ), ephemeral=True)
    try:
        await log_drop(guild, actor_id=interaction.user.id, channel_id=channel.id, reward=label,
                       winners_max=drop["winners_max"], expires_at=drop["expires_at"])
    except Exception:
        log.exception("[ECO_DROP] Log du drop impossible (guild=%s)", guild.id)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

@eco_drop.error
async def eco_drop_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)
