"""
cogs/eco/eco_drop.py — /eco drop <récompense> : lance un drop dans un salon (admin).

Une sous-commande par récompense (Paul, 2026-12), chacune avec UNIQUEMENT
ses options — Discord ne sait pas masquer une option selon le choix d'une
autre, d'où la fin de l'ancienne option `recompense` + `montant`/`article` :
  /eco drop argent       montant
  /eco drop article      article (liste des articles de la boutique)
  /eco drop invitations  nombre
  /eco drop exp          quantite
  + pour toutes : gagnants, duree, salon.

Le premier qui clique sur « Récupérer » gagne, ou les N premiers avec
`gagnants`. Le drop se ferme à la fin de la durée (cf.
cogs/events/eco_drop_listener.py). Une seule clé de maintenance pour les 4 :
« eco_drop ».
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
                        channel, *, actor=None) -> tuple[Optional[str], Optional[dict]]:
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
        if actor is not None and item["type"] in ("role", "temp_role") and item.get("role_id"):
            from utils.role_safety import actor_role_problem
            problem = actor_role_problem(actor, guild.get_role(item["role_id"]))
            if problem:
                return problem, None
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
# 🚀 Lancement commun aux 4 sous-commandes
# ============================================================

async def launch_drop(
    interaction: discord.Interaction, kind: str, *, amount: Optional[int] = None, article: Optional[str] = None,
    gagnants: Optional[int] = 1, duree: Optional[int] = 10, salon: Optional[discord.TextChannel] = None,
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
    error, item = await validate_drop(guild, kind, amount, article, channel, actor=interaction.user)
    if error:
        await interaction.followup.send(view=error_container(error), ephemeral=True)
        return

    drop = None
    try:
        drop = await drops.create_drop(
            guild.id, channel.id, interaction.user.id, reward_type=kind,
            amount=amount if kind != "item" else None, item=item,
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
# 🎉 Groupe : /eco drop
# ============================================================

eco_drop = app_commands.Group(
    name="drop",
    description="🎉 Lance un drop : le premier à cliquer gagne la récompense",
    guild_only=True,
)

_COMMON = dict(
    gagnants="Nombre de gagnants : les N premiers à cliquer (1 par défaut, 20 max)",
    duree="Durée du drop en minutes (10 par défaut, 1440 max)",
    salon="Salon du drop (celui-ci par défaut)",
)
Winners = app_commands.Range[int, 1, drops.MAX_WINNERS]
Minutes = app_commands.Range[int, 1, drops.MAX_DURATION_MINUTES]


@eco_drop.command(name="argent", description="💰 Drop d'argent")
@app_commands.checks.cooldown(1, 10)
@app_commands.describe(montant="Montant d'argent à gagner", **_COMMON)
async def drop_argent(
    interaction: discord.Interaction,
    montant: app_commands.Range[int, 1, drops.MAX_MONEY],
    gagnants: Optional[Winners] = 1,
    duree: Optional[Minutes] = 10,
    salon: Optional[discord.TextChannel] = None,
) -> None:
    await launch_drop(interaction, "money", amount=montant, gagnants=gagnants, duree=duree, salon=salon)


@eco_drop.command(name="article", description="📦 Drop d'un article de la boutique")
@app_commands.checks.cooldown(1, 10)
@app_commands.describe(article="Article de la boutique à gagner", **_COMMON)
@app_commands.autocomplete(article=_article_autocomplete)
async def drop_article(
    interaction: discord.Interaction,
    article: str,
    gagnants: Optional[Winners] = 1,
    duree: Optional[Minutes] = 10,
    salon: Optional[discord.TextChannel] = None,
) -> None:
    await launch_drop(interaction, "item", article=article, gagnants=gagnants, duree=duree, salon=salon)


@eco_drop.command(name="invitations", description="🎟️ Drop d'invitations bonus (système d'invitations)")
@app_commands.checks.cooldown(1, 10)
@app_commands.describe(nombre="Nombre d'invitations bonus à gagner", **_COMMON)
async def drop_invitations(
    interaction: discord.Interaction,
    nombre: app_commands.Range[int, 1, drops.MAX_INVITES],
    gagnants: Optional[Winners] = 1,
    duree: Optional[Minutes] = 10,
    salon: Optional[discord.TextChannel] = None,
) -> None:
    await launch_drop(interaction, "invites", amount=nombre, gagnants=gagnants, duree=duree, salon=salon)


@eco_drop.command(name="exp", description="✨ Drop d'EXP bonus (système d'EXP)")
@app_commands.checks.cooldown(1, 10)
@app_commands.describe(quantite="Quantité d'EXP à gagner", **_COMMON)
async def drop_exp(
    interaction: discord.Interaction,
    quantite: app_commands.Range[int, 1, drops.MAX_EXP],
    gagnants: Optional[Winners] = 1,
    duree: Optional[Minutes] = 10,
    salon: Optional[discord.TextChannel] = None,
) -> None:
    await launch_drop(interaction, "exp", amount=quantite, gagnants=gagnants, duree=duree, salon=salon)


# ============================================================
# ❌ Gestion des erreurs
# ============================================================

async def _drop_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    await handle_app_command_error(interaction, error)

for _cmd in (drop_argent, drop_article, drop_invitations, drop_exp):
    _cmd.error(_drop_error)
