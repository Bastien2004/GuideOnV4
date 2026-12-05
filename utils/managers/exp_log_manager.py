"""
utils/managers/exp_log_manager.py — Logs du système d'EXP.

Salon choisi dans /exp config (ExpConfig.log_channel_id), DISTINCT des logs
de modération GuideOn : aucun salon = aucun log. Embeds, même présentation
que les logs économie (cf. utils/log_embed.py).

Journalisé :
  - /exp gestion : ajout, retrait, réinitialisation (EXP et niveau avant → après) ;
  - /exp config et le site : chaque modification de la configuration.
"""
from __future__ import annotations

import logging
from typing import Optional

import discord

from utils.log_embed import COLOR_ADD, COLOR_CONFIG, COLOR_REMOVE, send_log_embed
from utils.managers.exp_manager import exp_to_level, load_exp_config

log = logging.getLogger(__name__)

FOOTER = "Expérience · GuideOn"


async def send_exp_log(
    guild: discord.Guild, title: str, lines: list[str], *,
    cfg: Optional[dict] = None, color: discord.Colour = COLOR_CONFIG,
) -> bool:
    """Envoie un log EXP (embed) dans le salon configuré (ne lève jamais). True si envoyé."""
    try:
        cfg = cfg or await load_exp_config(guild.id)
    except Exception:
        log.exception("[EXP_LOG] Lecture de la config impossible (guild=%s)", guild.id)
        return False
    return await send_log_embed(guild, cfg.get("log_channel_id"), title, lines,
                                color=color, footer=FOOTER, tag="EXP_LOG")


async def log_admin_change(
    guild: discord.Guild, *, actor_id: int, target_id: int, action: str, before: int, after: int,
) -> None:
    """Modification manuelle de l'EXP d'un membre (/exp gestion)."""
    gained = after >= before and action != "reset"
    titles = {
        "add": "<:plus:1495444111505752154> Ajout d'EXP",
        "remove": "<:moins:1508532114465882285> Retrait d'EXP",
        "reset": "<:recharger:1495444327629852703> EXP réinitialisée",
    }
    diff = after - before
    lines = [
        f"**Membre** : <@{target_id}> (`{target_id}`)",
        f"**Par** : <@{actor_id}>",
    ]
    if action != "reset":
        lines.append(f"**Montant** : {'+' if diff >= 0 else ''}{diff:,} EXP".replace(",", " "))
    lines += [
        f"**EXP** : {before:,} ➜ **{after:,}**".replace(",", " "),
        f"**Niveau** : {exp_to_level(before)} ➜ **{exp_to_level(after)}**",
    ]
    await send_exp_log(guild, titles.get(action, "EXP modifiée"), lines, color=COLOR_ADD if gained else COLOR_REMOVE)


async def log_config_change(guild: discord.Guild, actor_id: int, change: str, *, cfg: Optional[dict] = None) -> None:
    """Modification de la configuration (/exp config ou le site)."""
    await send_exp_log(guild, "⚙️ Configuration EXP modifiée", [f"**Par** : <@{actor_id}>", change], cfg=cfg)
