"""
utils/boutique/effects.py — Effets sur Discord d'un changement de la boutique.

  - MP à la personne concernée (activation, résiliation, fin, rappel) ;
  - message dans le salon de l'équipe (settings.shop_log_channel_id) ;
  - Avatar Perso terminé → l'avatar du bot redevient normal sur ce serveur.

Rien ici ne doit faire échouer un achat : chaque effet est isolé et journalisé.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Iterable, Optional

import discord
from discord.ui import ActionRow, Button, LayoutView, Separator, TextDisplay

from utils.db.models.boutique import ShopRole
from utils.managers.boutique_subscription_manager import (
    SOURCE_LABELS, SOURCE_MANUAL, SOURCE_SITE, SOURCE_VIP, Change, renews, slots_limit,
)
from utils.settings import settings
from utils.system_colors import system_container

log = logging.getLogger(__name__)

ROLE_EMOJI = {ShopRole.VIP: "🌟", ShopRole.GOLD_PLUS: "✨", ShopRole.AVATAR_PERSO: "🖼️"}
_DM_DELAY_SECONDS = 0.5     # beaucoup de fins d'un coup (synchronisation) : pas de rafale de MP


def role_label(role: ShopRole) -> str:
    return f"{ROLE_EMOJI[role]} {role.value}"


def date_label(dt) -> str:
    return f"<t:{int(dt.timestamp())}:D>"


def guild_label(bot, guild_id: str) -> str:
    guild = bot.get_guild(int(guild_id))
    return f"**{discord.utils.escape_markdown(guild.name)}**" if guild is not None else f"le serveur `{guild_id}`"


def target_label(bot, sub: dict) -> str:
    if sub["role"] is ShopRole.VIP:
        return f"<@{sub['discord_id']}>"
    return guild_label(bot, sub["discord_id"])


# ============================================================
# ✉️ Messages privés
# ============================================================

def _dm_view(title: str, body: str, *, renew: bool = False) -> LayoutView:
    view = LayoutView(timeout=None)
    c = system_container("premium")
    c.add_item(TextDisplay(f"# {title}"))
    c.add_item(Separator())
    c.add_item(TextDisplay(body))
    c.add_item(Separator())
    c.add_item(ActionRow(Button(
        label="Voir les offres" if renew else "Gérer mon abonnement", emoji="🛒",
        style=discord.ButtonStyle.link, url=settings.shop_url if renew else settings.account_url,
    )))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# GuideOn Studio"))
    view.add_item(c)
    return view


def recipient(sub: dict) -> Optional[int]:
    """Qui prévenir : le payeur, sinon le VIP lui-même. Un serveur seul n'a personne à prévenir."""
    if sub["payer_id"]:
        return int(sub["payer_id"])
    return int(sub["discord_id"]) if sub["role"] is ShopRole.VIP else None


def change_dm(bot, change: Change) -> Optional[LayoutView]:
    """Le MP à envoyer pour ce changement, ou None."""
    sub, role = change.sub, change.sub["role"]
    where = "" if role is ShopRole.VIP else f" sur {guild_label(bot, sub['discord_id'])}"

    if change.action == "ajout" and sub["source"] in (SOURCE_SITE, SOURCE_MANUAL):
        if sub["source"] == SOURCE_MANUAL and not change.gained:
            return None
        lines = [f"Ton accès **{role.value}** est **actif**{where}. Merci pour ton soutien !"]
        if role is ShopRole.VIP and slots_limit():
            how = ("fais `/boutique` sur le serveur de ton choix." if settings.vip_slots_in_bot
                   else "choisis-les depuis ton espace client.")
            lines.append(f"🎁 Il comprend **{slots_limit()} Gold+** à attribuer à tes serveurs : {how}")
        if role is ShopRole.AVATAR_PERSO:
            lines.append("L'équipe GuideOn va s'occuper de ton avatar : ouvre un ticket sur le support avec ton image.")
        if sub["expires_at"] is not None and not renews(sub):
            lines.append(f"-# Valable jusqu'au {date_label(sub['expires_at'])}.")
        return _dm_view(f"{role_label(role)} activé", "\n".join(lines))

    if change.action == "résiliation":
        return _dm_view(f"{role_label(role)} : résiliation enregistrée",
                        f"Ton **{role.value}**{where} ne sera **plus renouvelé**.\n"
                        f"Tu gardes tous les avantages jusqu'au {date_label(sub['expires_at'])}.")

    if change.action == "fin" and change.lost and sub["source"] != SOURCE_VIP:
        lines = [f"Ton **{role.value}**{where} a **pris fin**."]
        if role is ShopRole.GOLD_PLUS:
            lines.append("Tes réglages sont **gardés** : ce qui dépasse la version gratuite est en pause "
                         "et reviendra si le serveur repasse Gold+.")
        return _dm_view(f"{role_label(role)} terminé", "\n".join(lines), renew=True)
    return None


def reminder_dm(bot, sub: dict) -> LayoutView:
    role = sub["role"]
    where = "" if role is ShopRole.VIP else f" sur {guild_label(bot, sub['discord_id'])}"
    return _dm_view(f"{role_label(role)} : bientôt terminé",
                    f"Ton **{role.value}**{where} se termine le {date_label(sub['expires_at'])}.", renew=True)


async def send_dm(bot, user_id: Optional[int], view: Optional[LayoutView]) -> None:
    if user_id is None or view is None:
        return
    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        await user.send(view=view)
    except discord.HTTPException:       # MP fermés, compte supprimé…
        log.info("[BOUTIQUE] MP impossible à %s", user_id)
    await asyncio.sleep(_DM_DELAY_SECONDS)


# ============================================================
# 📣 Salon de l'équipe
# ============================================================

_ACTION_EMOJI = {"ajout": "🟢", "renouvellement": "🔁", "résiliation": "🟠", "fin": "🔴"}


def team_line(bot, change: Change) -> str:
    sub = change.sub
    parts = [f"{_ACTION_EMOJI.get(change.action, '•')} **{change.action.capitalize()}** · "
             f"{role_label(sub['role'])} → {target_label(bot, sub)} (`{sub['discord_id']}`)"]
    details = [SOURCE_LABELS[sub["source"]]]
    if sub["payer_id"]:
        details.append(f"payeur <@{sub['payer_id']}>")
    if sub["expires_at"] is not None:
        details.append(f"fin {date_label(sub['expires_at'])}" if not renews(sub)
                       else f"échéance {date_label(sub['expires_at'])}")
    if change.action == "fin":
        details.append(sub["end_reason"] or "raison inconnue")
        if not change.lost:
            details.append("accès gardé (autre abonnement actif)")
    if sub["role"] is ShopRole.AVATAR_PERSO and change.action == "ajout" and sub["source"] == SOURCE_SITE:
        details.append("**avatar à appliquer** avec `/dev avatar_bot`")
    parts.append("-# " + " · ".join(details))
    return "\n".join(parts)


async def _send_team(bot, changes: list[Change]) -> None:
    if not settings.shop_log_channel_id:
        return
    channel = bot.get_channel(settings.shop_log_channel_id)
    if channel is None:
        log.warning("[BOUTIQUE] Salon d'équipe %s introuvable", settings.shop_log_channel_id)
        return
    # Les renouvellements mensuels n'apprennent rien à l'équipe : non envoyés.
    lines = [team_line(bot, c) for c in changes if c.action != "renouvellement"]
    for i in range(0, len(lines), 10):
        view = LayoutView(timeout=None)
        c = system_container("premium")
        c.add_item(TextDisplay("### 🛒 Boutique GuideOn"))
        c.add_item(Separator())
        c.add_item(TextDisplay("\n".join(lines[i:i + 10])[:3800]))
        view.add_item(c)
        try:
            await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("[BOUTIQUE] Envoi impossible dans le salon d'équipe", exc_info=True)


# ============================================================
# 🖼️ Avatar Perso
# ============================================================

async def _reset_avatar(bot, guild_id: str) -> None:
    from utils.managers.bot_avatar_manager import GuildNotFoundError, get_current_avatar_url, reset_guild_avatar
    if get_current_avatar_url(bot, int(guild_id)) is None:
        return
    try:
        await reset_guild_avatar(bot, int(guild_id), reason="Avatar Perso terminé")
    except (GuildNotFoundError, discord.HTTPException):
        log.warning("[BOUTIQUE] Avatar non retiré sur %s", guild_id, exc_info=True)


# ============================================================
# ▶️ Point d'entrée
# ============================================================

async def apply_effects(bot, changes: Iterable[Change], *, notify: bool = True) -> None:
    """À appeler (sur la boucle du bot) après chaque changement. Ne lève jamais."""
    changes = list(changes)
    try:
        await _send_team(bot, changes)
        for change in changes:
            if change.lost and change.sub["role"] is ShopRole.AVATAR_PERSO:
                await _reset_avatar(bot, change.sub["discord_id"])
            if notify:
                await send_dm(bot, recipient(change.sub), change_dm(bot, change))
    except Exception:
        log.exception("[BOUTIQUE] Effets Discord en erreur (les accès, eux, sont bien enregistrés)")


_background: set[asyncio.Task] = set()


def schedule_effects(bot, changes: Iterable[Change], *, notify: bool = True) -> None:
    """Comme apply_effects, sans faire attendre l'appelant (réponse au site)."""
    changes = list(changes)
    if not changes:
        return
    task = asyncio.get_running_loop().create_task(apply_effects(bot, changes, notify=notify))
    _background.add(task)
    task.add_done_callback(_background.discard)
