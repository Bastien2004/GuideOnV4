"""
utils/managers/eco_log_manager.py — Logs du système d'économie + départs.

Envoie un message (Components V2) dans le salon choisi dans /eco config
(EcoConfig.log_channel_id). Aucun salon configuré = aucun log.

Toujours envoyé avec AllowedMentions.none() : les mentions s'affichent
mais ne notifient personne. Un échec d'envoi (salon supprimé, permission
retirée) est seulement journalisé en console : il ne doit jamais faire
échouer l'action économique qui a déjà été enregistrée.

Prévu pour accueillir les futurs mouvements (dons /eco pay, achats
boutique) : il suffit d'ajouter une fonction log_xxx() qui appelle
send_eco_log().
"""
from __future__ import annotations

import logging
from typing import Optional

import discord
from discord.ui import Container, LayoutView, Separator, TextDisplay

from utils.managers.eco_manager import EcoMutationResult, find_departed, load_eco_config, money, wipe_member

log = logging.getLogger(__name__)


async def send_eco_log(guild: discord.Guild, title: str, lines: list[str], *, cfg: Optional[dict] = None) -> None:
    """Envoie un log économie dans le salon configuré (ne lève jamais)."""
    try:
        cfg = cfg or await load_eco_config(guild.id)
        channel_id = cfg.get("log_channel_id")
        if not channel_id:
            return
        channel = guild.get_channel(channel_id)
        if channel is None or not hasattr(channel, "send"):
            log.warning("[ECO_LOG] Salon de logs %s introuvable (guild=%s)", channel_id, guild.id)
            return

        view = LayoutView(timeout=None)
        container = Container()
        container.add_item(TextDisplay(f"### {title}"))
        container.add_item(Separator())
        container.add_item(TextDisplay("\n".join(lines)))
        container.add_item(Separator())
        container.add_item(TextDisplay(f"-# {cfg.get('currency_name', '')} · <t:{int(discord.utils.utcnow().timestamp())}:f>"))
        view.add_item(container)

        await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        log.warning("[ECO_LOG] Envoi impossible (guild=%s)", guild.id)
    except Exception:
        log.exception("[ECO_LOG] Erreur inattendue (guild=%s)", guild.id)


async def log_admin_change(
    guild: discord.Guild, result: EcoMutationResult, *, actor_id: int, reason: Optional[str]
) -> None:
    """Ajout ou retrait d'argent par un admin (/eco gestion)."""
    cfg = await load_eco_config(guild.id)
    added = result.amount_applied > 0
    title = (
        "<:plus:1495444111505752154> Ajout d'argent" if added
        else "<:moins:1508532114465882285> Retrait d'argent"
    )
    sign = "+" if added else ""
    lines = [
        f"**Membre** : <@{result.user_id}>",
        f"**Par** : <@{actor_id}>",
        f"**Montant** : {sign}{money(result.amount_applied, cfg)}",
        f"**Solde** : {money(result.old_balance, cfg)} ➜ **{money(result.new_balance, cfg)}**",
    ]
    if reason:
        lines.append(f"**Raison** : {discord.utils.escape_markdown(reason)}")
    await send_eco_log(guild, title, lines, cfg=cfg)


async def log_departure(guild: discord.Guild, user_id: int, lost: int) -> None:
    """Membre parti du serveur : solde remis à 0."""
    cfg = await load_eco_config(guild.id)
    lines = [
        f"**Membre** : <@{user_id}> (`{user_id}`)",
        f"**Solde perdu** : {money(lost, cfg)}",
    ]
    await send_eco_log(guild, "🚪 Départ du serveur", lines, cfg=cfg)


OFFLINE_LOG_MAX_LINES = 20


async def log_offline_departures(guild: discord.Guild, wiped: list[tuple[int, int]]) -> None:
    """Départs rattrapés au démarrage : UN seul message groupé (pas de spam)."""
    cfg = await load_eco_config(guild.id)
    lines = [f"<@{uid}> (`{uid}`) : -{money(lost, cfg)}" for uid, lost in wiped[:OFFLINE_LOG_MAX_LINES]]
    if len(wiped) > OFFLINE_LOG_MAX_LINES:
        lines.append(f"-# … et {len(wiped) - OFFLINE_LOG_MAX_LINES} autre(s).")
    lines.append("-# Départs survenus pendant que le bot était hors ligne.")
    await send_eco_log(guild, f"🚪 Départs du serveur ({len(wiped)})", lines, cfg=cfg)


async def log_config_change(guild: discord.Guild, actor_id: int, change: str) -> None:
    """Modification de la configuration (/eco config)."""
    await send_eco_log(guild, "⚙️ Configuration modifiée", [f"**Par** : <@{actor_id}>", change])


# ============================================================
# 🚪 Départs : solde remis à 0
# ============================================================

async def handle_departure(guild: discord.Guild, user_id: int) -> int:
    """Remet à 0 le solde d'un membre parti et le journalise. Renvoie le montant perdu."""
    lost = await wipe_member(guild.id, user_id)
    if lost:
        await log_departure(guild, user_id, lost)
    return lost


def member_cache_complete(guild: discord.Guild) -> bool:
    """True si le bot connaît TOUS les membres du serveur (sinon on ne purge rien)."""
    if not guild.chunked:
        return False
    member_count = guild.member_count or 0
    return len(guild.members) >= member_count


async def reconcile_departures(guild: discord.Guild) -> int:
    """Remet à 0 les membres partis pendant que le bot était hors ligne.

    Ne fait RIEN si la liste des membres n'est pas complète : un membre
    absent du cache n'est pas forcément parti. Un seul log groupé.
    """
    if not member_cache_complete(guild):
        return 0
    departed = await find_departed(guild.id, (m.id for m in guild.members))
    wiped = []
    for user_id in departed:
        lost = await wipe_member(guild.id, user_id)
        if lost:
            wiped.append((user_id, lost))
    if wiped:
        await log_offline_departures(guild, wiped)
    return len(wiped)


# ============================================================
# 💸 Dons (/eco pay)
# ============================================================

async def log_transfer(guild: discord.Guild, result, *, message: Optional[str] = None) -> None:
    """Don entre membres (/eco pay). `result` : EcoTransferResult."""
    cfg = await load_eco_config(guild.id)
    lines = [
        f"**De** : <@{result.sender_id}> (`{result.sender_id}`)",
        f"**À** : <@{result.receiver_id}> (`{result.receiver_id}`)",
        f"**Montant** : {money(result.amount, cfg)}",
        f"**Soldes** : envoyeur {money(result.sender_old, cfg)} ➜ {money(result.sender_new, cfg)} · "
        f"receveur {money(result.receiver_old, cfg)} ➜ {money(result.receiver_new, cfg)}",
    ]
    if message:
        lines.append(f"**Message** : {discord.utils.escape_markdown(message)}")
    await send_eco_log(guild, "💸 Don entre membres", lines, cfg=cfg)
