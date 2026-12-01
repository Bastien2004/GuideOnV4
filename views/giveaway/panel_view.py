"""
views/giveaway/panel_view.py — Message public d'un giveaway.

Construit le LayoutView affiché dans le salon. Réutilisé :
- à l'envoi initial du giveaway
- à chaque update de compteur de participants (regroupée, voir
  utils/giveaway_logic.schedule_panel_refresh)
- à la clôture (affiche les gagnants)

2026-12-01 : participation par bouton "Participer" pour les nouveaux
giveaways (entry_mode="button"). Le bouton n'a pas de callback ici : les
clics sont traités par l'élément persistant GiveawayJoinButton
(views/giveaway/join_button.py), enregistré au démarrage, y compris après
un redémarrage du bot. Les giveaways créés avant cette version gardent la
réaction 🎉 (entry_mode="reaction") jusqu'à leur fin.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import discord
from discord import ButtonStyle
from discord.ui import ActionRow, Button, Container, LayoutView, Separator, TextDisplay

from utils.db.models.giveaway import ENTRY_MODE_BUTTON

JOIN_CUSTOM_ID_PREFIX = "giveaway:join:"


def join_custom_id(giveaway_id: str) -> str:
    return f"{JOIN_CUSTOM_ID_PREFIX}{giveaway_id}"


def _format_requirements(req: dict, guild: Optional[discord.Guild]) -> list[str]:
    """Liste des lignes de prérequis à afficher. Vide si aucun."""
    lines: list[str] = []
    role_id = req.get("role_id")
    if role_id:
        lines.append(f"• Avoir le rôle <@&{role_id}>")
    min_invites = req.get("min_invites")
    if min_invites:
        lines.append(f"• Avoir au moins **{min_invites}** invitation(s)")
    min_age = req.get("min_server_age_days")
    if min_age:
        s = "s" if min_age > 1 else ""
        lines.append(f"• Être sur le serveur depuis au moins **{min_age}** jour{s}")
    min_account = req.get("min_account_age_days")
    if min_account:
        s = "s" if min_account > 1 else ""
        lines.append(f"• Compte Discord créé depuis au moins **{min_account}** jour{s}")
    forbidden_role_id = req.get("forbidden_role_id")
    if forbidden_role_id:
        lines.append(f"• **Ne pas** avoir le rôle <@&{forbidden_role_id}>")
    return lines


def _format_bonus(bonus_entries: list) -> list[str]:
    return [
        f"• <@&{b['role_id']}> : **+{b['extra']}** participation{'s' if b['extra'] > 1 else ''}"
        for b in bonus_entries or [] if b.get("role_id") and b.get("extra")
    ]


def build_giveaway_panel(
    giveaway_data: dict, guild: Optional[discord.Guild] = None
) -> LayoutView:
    """
    Construit le panneau public du giveaway. `giveaway_data` est le dict renvoyé
    par le manager : id, prize, winners_count, end_time, ended, host_id,
    participants_count (optionnel — sinon 0), winners, requirements,
    entry_mode (défaut : bouton), bonus_entries.
    """
    view = LayoutView(timeout=None)
    container = Container()

    gid = giveaway_data["id"]
    prize = giveaway_data["prize"]
    winners_count = giveaway_data["winners_count"]
    end_time = giveaway_data["end_time"]
    ended = giveaway_data.get("ended", False)
    host_id = giveaway_data["host_id"]
    winners = giveaway_data.get("winners", [])
    participants_count = giveaway_data.get("participants_count", 0)
    requirements = giveaway_data.get("requirements", {}) or {}
    entry_mode = giveaway_data.get("entry_mode") or ENTRY_MODE_BUTTON
    bonus_entries = giveaway_data.get("bonus_entries") or []

    # Normalisation end_time tz-aware (compat SQLite)
    if isinstance(end_time, datetime) and end_time.tzinfo is None:
        end_time = end_time.replace(tzinfo=timezone.utc)
    end_ts = int(end_time.timestamp()) if isinstance(end_time, datetime) else int(end_time)

    # --- En-tête ---
    container.add_item(TextDisplay("# 🎉 GIVEAWAY TERMINÉ" if ended else "# 🎉 GIVEAWAY"))
    container.add_item(Separator())

    # --- Corps ---
    if ended:
        if winners:
            mentions = " ".join(f"<@{w}>" for w in winners)
            container.add_item(TextDisplay(
                f"🏆 **Prix :** {prize}\n"
                f"🎊 **Gagnant(s) :** {mentions}"
            ))
        else:
            container.add_item(TextDisplay(
                f"🏆 **Prix :** {prize}\n"
                f"😔 **Aucun gagnant** — pas assez de participants éligibles."
            ))
        container.add_item(TextDisplay(
            f"🆔 **ID :** `{gid}`\n"
            f"👤 **Participants :** {participants_count}"
        ))
    else:
        container.add_item(TextDisplay(
            f"🏆 **Prix :** {prize}\n"
            f"👥 **Gagnants tirés :** {winners_count}\n"
            f"👤 **Participants :** {participants_count}\n"
            f"📅 **Se termine :** <t:{end_ts}:R>\n"
            f"🆔 **ID :** `{gid}`"
        ))

    # --- Prérequis ---
    req_lines = _format_requirements(requirements, guild)
    if req_lines:
        container.add_item(Separator())
        container.add_item(TextDisplay(
            "📋 **Prérequis pour participer :**\n" + "\n".join(req_lines)
        ))

    # --- Participations bonus ---
    bonus_lines = _format_bonus(bonus_entries)
    if bonus_lines and not ended:
        container.add_item(Separator())
        container.add_item(TextDisplay(
            "🍀 **Chances supplémentaires :**\n" + "\n".join(bonus_lines)
        ))

    # --- Call-to-action ---
    if not ended:
        container.add_item(Separator())
        if entry_mode == ENTRY_MODE_BUTTON:
            container.add_item(ActionRow(Button(
                label="Participer",
                emoji="🎉",
                style=ButtonStyle.success,
                custom_id=join_custom_id(gid),
            )))
        else:
            container.add_item(TextDisplay("🎊 **Réagissez avec 🎉 pour participer !**"))

    # --- Footer ---
    container.add_item(Separator())
    container.add_item(TextDisplay(f"-# Organisé par <@{host_id}> · GuideOn Studio"))

    view.add_item(container)
    return view
