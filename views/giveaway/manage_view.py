"""
views/giveaway/manage_view.py — Vue /giveaway manage <id>.

Affiche les infos d'un giveaway et propose des actions selon son état :
- En cours : Prolonger / Réduire / Terminer maintenant / Modifier le prix /
  Modifier le nombre de gagnants / Participants (Gold+) / Supprimer
- Terminé : Reroll (partiel) / Participants (Gold+) / Supprimer

2026-12-01 (audit giveaway + demandes de Paul) :
- toutes les actions passent par utils.giveaway_logic (clôture atomique avec
  annonce + DM, reroll partiel excluant les anciens gagnants, tirage
  revérifié) ;
- nouveaux : Réduire, Modifier le prix, Modifier le nombre de gagnants ;
- chaque action exige d'être administrateur au moment du clic, et est
  journalisée dans les logs de modération.

Actions destructives (Terminer / Supprimer) protégées par modal de confirmation.

2026-12-05 : les boutons d'action sont remplacés par UN menu déroulant
« ⚙️ Choisir une action » (mêmes actions, mêmes vérifications).
"""
from __future__ import annotations

import logging
from datetime import timezone
from typing import Optional

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, LayoutView, Select, Separator, TextDisplay

from utils.container_universel import error_container, success_container
from utils.giveaway_logic import (
    adjust_end_time,
    close_giveaway,
    count_eligible_replacements,
    log_action,
    refresh_panel_now,
    reroll,
)
from utils.managers.giveaway_manager import (
    count_participants,
    delete_giveaway,
    get_giveaway,
    get_participants,
    max_winners,
    update_giveaway,
    winners_limit_message,
)
from utils.perm_admin import is_admin
from views._components.text_modal import TextModal
from views.giveaway.create_view import MAX_PRIZE_LENGTH, fmt_duration, parse_duration
from utils.system_colors import system_container

log = logging.getLogger(__name__)

MAX_EXTEND_SECONDS = 30 * 86400  # 30 jours par clic


# ======================================================
# =================== BUILD VIEW =======================
# ======================================================

async def create_manage_view(giveaway_data: dict, guild: discord.Guild,
                             owner_id: int, is_gold_guild: bool) -> LayoutView:
    """Construit la vue de gestion."""
    view = LayoutView(timeout=300)
    container = system_container("giveaway")

    gid = giveaway_data["id"]
    prize = giveaway_data["prize"]
    winners_count = giveaway_data["winners_count"]
    end_time = giveaway_data["end_time"]
    if end_time.tzinfo is None:
        end_time = end_time.replace(tzinfo=timezone.utc)
    ended = giveaway_data["ended"]
    host_id = giveaway_data["host_id"]
    requirements = giveaway_data.get("requirements") or {}
    winners = giveaway_data.get("winners") or []
    history = giveaway_data.get("winners_history") or []
    bonus = giveaway_data.get("bonus_entries") or []

    nb_participants = await count_participants(gid)
    host = guild.get_member(host_id)
    host_display = host.mention if host else f"`ID {host_id}`"
    cancelled = any(h.get("type") == "cancelled" for h in history)
    status = "⚪ Annulé" if cancelled else ("🔴 Terminé" if ended else "🟢 En cours")
    end_display = (f"<t:{int(end_time.timestamp())}:f>" if ended
                   else f"<t:{int(end_time.timestamp())}:R>")

    # ── En-tête ───────────────────────────────────────
    container.add_item(TextDisplay(f"# 🛠️ Gestion · `{gid}`\n-# {status}"))
    container.add_item(Separator())

    # ── Infos ─────────────────────────────────────────
    info_lines = [
        f"🏆 **Prix :** {prize}",
        f"👥 **Gagnants à tirer :** {winners_count}",
        f"👤 **Participants :** {nb_participants}",
        f"📅 **{'Terminé' if ended else 'Fin'} :** {end_display}",
        f"🎤 **Organisateur :** {host_display}",
        f"🎟️ **Participation :** {'bouton' if giveaway_data.get('entry_mode') == 'button' else 'réaction 🎉'}",
    ]
    req_lines = []
    if requirements.get("role_id"):
        req_lines.append(f"  • Rôle requis : <@&{requirements['role_id']}>")
    if requirements.get("forbidden_role_id"):
        req_lines.append(f"  • Rôle interdit : <@&{requirements['forbidden_role_id']}>")
    if requirements.get("min_invites"):
        req_lines.append(f"  • Invitations : {requirements['min_invites']}+")
    if requirements.get("min_server_age_days"):
        req_lines.append(f"  • Ancienneté serveur : {requirements['min_server_age_days']}j+")
    if requirements.get("min_account_age_days"):
        req_lines.append(f"  • Âge du compte : {requirements['min_account_age_days']}j+")
    if req_lines:
        info_lines += ["", "📋 **Prérequis :**", *req_lines]
    if bonus:
        info_lines += ["", "🍀 **Participations bonus :**",
                       *[f"  • <@&{b['role_id']}> : +{b['extra']}" for b in bonus]]
    container.add_item(TextDisplay("### 📊 Informations\n" + "\n".join(info_lines)))

    # ── Gagnants (si terminé) ─────────────────────────
    if ended:
        container.add_item(Separator())
        rerolls = sum(1 for h in history if h.get("type") == "reroll")
        suffix = f"\n-# {rerolls} reroll(s) effectué(s)" if rerolls else ""
        if winners:
            mentions = " ".join(f"<@{w}>" for w in winners)
            container.add_item(TextDisplay(f"### 🏆 Gagnants\n{mentions}{suffix}"))
        else:
            container.add_item(TextDisplay(
                f"### 🏆 Gagnants\n-# 😔 Aucun gagnant — pas de participant éligible.{suffix}"
            ))

    container.add_item(Separator())

    # ── Actions (menu déroulant) ──────────────────────
    actions: list[tuple[str, str, str, str, object]] = []  # (valeur, libellé, emoji, description, callback)
    if not ended:
        container.add_item(TextDisplay(
            "### ⚙️ Actions\n"
            "-# Prolonger, réduire ou terminer le giveaway, modifier le prix ou le nombre de gagnants, "
            "voir les participants *(Gold+)* ou le supprimer."
        ))
        actions += [
            ("extend", "Prolonger", "⏱️", "Repousse la fin", _cb_adjust_time(gid, guild, owner_id, is_gold_guild, extend=True)),
            ("reduce", "Réduire", "⏳", "Avance la fin", _cb_adjust_time(gid, guild, owner_id, is_gold_guild, extend=False)),
            ("end", "Terminer maintenant", "🛑", "Tire les gagnants tout de suite", _cb_end_now(gid, guild, owner_id, is_gold_guild)),
            ("prize", "Modifier le prix", "✏️", "Change le lot du giveaway", _cb_edit_prize(gid, guild, owner_id, is_gold_guild)),
            ("winners", "Modifier le nombre de gagnants", "🏆", "Change le nombre de gagnants",
             _cb_edit_winners_count(gid, guild, owner_id, is_gold_guild)),
        ]
    else:
        # Reroll impossible si plus aucun participant éligible n'a jamais
        # gagné (Paul, 2026-12-01) : l'action n'est pas proposée.
        can_reroll = (not cancelled) and await count_eligible_replacements(guild, giveaway_data, limit=1) > 0
        actions_text = (
            "### ⚙️ Actions\n"
            "-# Reroll (remplace tout ou partie des gagnants, anciens gagnants exclus), "
            "participants *(Gold+)* ou suppression."
        )
        if not can_reroll and not cancelled:
            actions_text += "\n-# ⚠️ Aucun participant éligible : reroll impossible."
        container.add_item(TextDisplay(actions_text))
        if can_reroll:
            actions.append(("reroll", "Reroll", "🔄", "Remplace des gagnants", _cb_reroll(gid, guild, owner_id, is_gold_guild)))
    actions += [
        ("participants", "Participants", "👥", "Liste des participants (Gold+)"
         if not is_gold_guild else "Liste des participants", _cb_view_participants(gid, guild, owner_id, is_gold_guild)),
        ("delete", "Supprimer", "🗑️", "Supprime le giveaway (confirmation)", _cb_delete(gid, guild, owner_id, is_gold_guild)),
    ]
    container.add_item(ActionRow(_actions_select(actions)))

    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


# ======================================================
# ===================== HELPERS ========================
# ======================================================

def _actions_select(actions: list) -> Select:
    """Menu « Choisir une action » : chaque option appelle le callback de l'ancien bouton."""
    callbacks = {value: cb for value, _label, _emoji, _desc, cb in actions}
    select = Select(
        placeholder="⚙️ Choisir une action",
        min_values=1, max_values=1,
        options=[SelectOption(label=label, value=value, emoji=emoji, description=desc[:100])
                 for value, label, emoji, desc, _cb in actions],
    )

    async def on_select(interaction: Interaction) -> None:
        value = select.values[0] if select.values else None
        cb = callbacks.get(value)
        if cb is not None:
            await cb(interaction)

    select.callback = on_select
    return select


def _guard(owner_id: int):
    """Auteur de la commande ET administrateur au moment du clic."""
    async def check(interaction: Interaction) -> bool:
        if interaction.user.id != owner_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** peut utiliser ce menu."),
                ephemeral=True,
            )
            return False
        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur** pour gérer un giveaway."),
                ephemeral=True,
            )
            return False
        return True
    return check


async def _rerender_root(interaction: Interaction, gid: str, guild: discord.Guild,
                         owner_id: int, is_gold_guild: bool):
    """Recharge les données et réaffiche la vue principale (edit du message)."""
    fresh = await get_giveaway(gid)
    if fresh is None:
        return
    new_view = await create_manage_view(fresh, guild, owner_id, is_gold_guild)
    try:
        if interaction.response.is_done():
            await interaction.edit_original_response(view=new_view)
        else:
            await interaction.response.edit_message(view=new_view)
    except (discord.NotFound, discord.HTTPException):
        log.warning("[Giveaway] Re-render manage impossible (msg supprimé ?)")


async def _refresh_public_panel(gid: str, guild: discord.Guild):
    """Compatibilité : met à jour le message public du giveaway."""
    await refresh_panel_now(guild, gid)


async def _ack(inter: Interaction) -> None:
    """Accuse réception d'une soumission de modal sans nouveau message (le
    panneau de gestion est ensuite modifié via edit_original_response)."""
    try:
        await inter.response.defer()
    except (discord.NotFound, discord.HTTPException):
        pass


# ======================================================
# ===================== CALLBACKS ======================
# ======================================================

def _cb_adjust_time(gid, guild, owner_id, is_gold_guild, *, extend: bool):
    """Prolonger (extend=True) ou Réduire (extend=False)."""
    check = _guard(owner_id)
    verb = "Prolonger" if extend else "Réduire"

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        data = await get_giveaway(gid)
        if data is None or data["ended"]:
            await interaction.response.send_message(
                view=error_container("Giveaway introuvable ou déjà terminé."),
                ephemeral=True,
            )
            return

        async def on_submit(inter: Interaction, value: str):
            secs = parse_duration(value)
            if secs <= 0:
                await inter.response.send_message(
                    view=error_container("Format invalide. Ex : `1h`, `30m`, `2d`."),
                    ephemeral=True,
                )
                return
            if secs > MAX_EXTEND_SECONDS:
                await inter.response.send_message(
                    view=error_container("Maximum **30 jours** à la fois."),
                    ephemeral=True,
                )
                return
            updated, error = await adjust_end_time(gid, secs if extend else -secs)
            if error is not None:
                await inter.response.send_message(view=error_container(error), ephemeral=True)
                return
            await _ack(inter)
            await refresh_panel_now(guild, gid)
            new_ts = int(updated["end_time"].timestamp())
            await log_action(
                guild.id, inter.user.id,
                f"Giveaway {'prolongé' if extend else 'réduit'} de {fmt_duration(secs)}",
                updated, f"Nouvelle fin : <t:{new_ts}:f>",
            )
            await _rerender_root(inter, gid, guild, owner_id, is_gold_guild)
            await inter.followup.send(
                view=success_container(
                    f"Giveaway {'prolongé' if extend else 'réduit'} de **{fmt_duration(secs)}**.\n"
                    f"-# Nouvelle fin : <t:{new_ts}:R>"
                ),
                ephemeral=True,
            )

        modal = TextModal(
            title=f"{'⏱️' if extend else '⏳'} {verb} le giveaway",
            label=f"Durée à {'ajouter' if extend else 'retirer'} (ex: 1h, 30m)",
            placeholder="1h, 30m, 2d…",
            default="1h",
            min_length=2, max_length=20,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_end_now(gid, guild, owner_id, is_gold_guild):
    check = _guard(owner_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def on_submit(inter: Interaction, value: str):
            if value.strip().upper() != "TERMINER":
                await inter.response.send_message(
                    view=error_container("Confirmation invalide. Tape `TERMINER` exactement."),
                    ephemeral=True,
                )
                return
            await _ack(inter)
            # Même chemin que la fin automatique : clôture atomique, tirage
            # revérifié, annonce publique et DM (audit n°2 et n°4).
            winners = await close_giveaway(inter.client, gid, actor_id=inter.user.id)
            if winners is None:
                await inter.followup.send(
                    view=error_container("Giveaway déjà terminé (ou en cours de clôture)."),
                    ephemeral=True,
                )
            else:
                await inter.followup.send(
                    view=success_container(
                        f"Giveaway **terminé**. {len(winners)} gagnant(s) tiré(s), annonce publiée."
                    ),
                    ephemeral=True,
                )
            await _rerender_root(inter, gid, guild, owner_id, is_gold_guild)

        modal = TextModal(
            title="🛑 Terminer le giveaway",
            label="Tape TERMINER pour confirmer",
            placeholder="TERMINER",
            default="",
            min_length=1, max_length=10,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_edit_prize(gid, guild, owner_id, is_gold_guild):
    check = _guard(owner_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        data = await get_giveaway(gid)
        if data is None or data["ended"]:
            await interaction.response.send_message(
                view=error_container("Giveaway introuvable ou déjà terminé."), ephemeral=True,
            )
            return

        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            if not value:
                await inter.response.send_message(view=error_container("Le prix ne peut pas être **vide**."), ephemeral=True)
                return
            fresh = await get_giveaway(gid)
            if fresh is None or fresh["ended"]:
                await inter.response.send_message(view=error_container("Giveaway déjà terminé."), ephemeral=True)
                return
            old = fresh["prize"]
            updated = await update_giveaway(gid, prize=value)
            await _ack(inter)
            await refresh_panel_now(guild, gid)
            await log_action(guild.id, inter.user.id, "Prix du giveaway modifié", updated, f"Avant : {old[:400]}")
            await _rerender_root(inter, gid, guild, owner_id, is_gold_guild)

        modal = TextModal(
            title="✏️ Modifier le prix",
            label="Nouveau prix",
            placeholder="Ex : Nitro classique 1 mois",
            default=data["prize"],
            min_length=1, max_length=MAX_PRIZE_LENGTH,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_edit_winners_count(gid, guild, owner_id, is_gold_guild):
    check = _guard(owner_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        data = await get_giveaway(gid)
        if data is None or data["ended"]:
            await interaction.response.send_message(
                view=error_container("Giveaway introuvable ou déjà terminé."), ephemeral=True,
            )
            return

        async def on_submit(inter: Interaction, value: str):
            try:
                n = int(value.strip())
            except ValueError:
                await inter.response.send_message(view=error_container("Le nombre doit être un **entier**."), ephemeral=True)
                return
            if n < 1:
                await inter.response.send_message(view=error_container("Il faut au moins **1 gagnant**."), ephemeral=True)
                return
            if n > max_winners(guild.id):
                await inter.response.send_message(view=error_container(winners_limit_message(guild.id)), ephemeral=True)
                return
            fresh = await get_giveaway(gid)
            if fresh is None or fresh["ended"]:
                await inter.response.send_message(view=error_container("Giveaway déjà terminé."), ephemeral=True)
                return
            old = fresh["winners_count"]
            updated = await update_giveaway(gid, winners_count=n)
            await _ack(inter)
            await refresh_panel_now(guild, gid)
            await log_action(guild.id, inter.user.id, "Nombre de gagnants modifié", updated, f"{old} → {n}")
            await _rerender_root(inter, gid, guild, owner_id, is_gold_guild)

        modal = TextModal(
            title="✏️ Nombre de gagnants",
            label=f"Nombre de gagnants (1 à {max_winners(guild.id)})",
            placeholder="1, 2, 5…",
            default=str(data["winners_count"]),
            min_length=1, max_length=3,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _member_label(guild: discord.Guild, uid: int) -> str:
    member = guild.get_member(uid)
    return (member.display_name if member else f"Utilisateur {uid}")[:100]


def _cb_reroll(gid, guild, owner_id, is_gold_guild):
    """Reroll partiel : choix des gagnants à remplacer, puis confirmation."""
    check = _guard(owner_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        data = await get_giveaway(gid)
        if data is None or not data["ended"]:
            await interaction.response.send_message(
                view=error_container("Giveaway introuvable ou pas encore terminé."), ephemeral=True,
            )
            return

        winners = list(data.get("winners") or [])
        needed = len(winners) if winners else data["winners_count"]
        # Remplaçants possibles (éligibles, jamais gagnants), calculé une
        # fois à l'ouverture : sert à griser la confirmation.
        available = await count_eligible_replacements(guild, data, limit=needed)
        if available == 0:
            await interaction.response.send_message(
                view=error_container("Aucun participant éligible : reroll impossible."), ephemeral=True,
            )
            return
        state = {"selected": list(winners)[:available]}

        async def do_reroll(inter: Interaction, replace: Optional[list[int]]):
            if not await check(inter):
                return
            try:
                await inter.response.defer()
            except (discord.NotFound, discord.HTTPException):
                pass
            result = await reroll(inter.client, gid, replace=replace, actor_id=inter.user.id)
            if isinstance(result, str):
                await inter.followup.send(view=error_container(result), ephemeral=True)
                return
            new, replaced = result
            if new:
                msg = f"Reroll effectué : **{len(new)}** nouveau(x) gagnant(s), annonce publiée."
            else:
                msg = "Aucun autre participant éligible : aucun nouveau gagnant n'a pu être tiré."
            await _rerender_root(inter, gid, guild, owner_id, is_gold_guild)
            await inter.followup.send(view=success_container(msg), ephemeral=True)

        async def on_back(inter: Interaction):
            if not await check(inter):
                return
            await _rerender_root(inter, gid, guild, owner_id, is_gold_guild)

        def build() -> LayoutView:
            v = LayoutView(timeout=300)
            c = system_container("giveaway")
            c.add_item(TextDisplay(f"# 🔄 Reroll · `{gid}`"))
            c.add_item(TextDisplay(
                "-# Les gagnants sélectionnés sont remplacés par de nouveaux gagnants tirés parmi les "
                "participants **encore éligibles**. Les anciens gagnants ne peuvent pas être retirés au sort."
            ))
            c.add_item(Separator())
            back = Button(label="Retour", style=ButtonStyle.secondary, emoji="↩️")
            back.callback = on_back
            c.add_item(TextDisplay(
                f"-# 👥 Remplaçant(s) éligible(s) disponible(s) : **{available}**"
                + (" ou plus" if available >= needed else "")
            ))
            if winners:
                select = Select(
                    placeholder="Gagnants à remplacer",
                    min_values=1, max_values=min(len(winners), 25),
                    options=[
                        SelectOption(label=_member_label(guild, w), value=str(w), default=w in state["selected"])
                        for w in winners[:25]
                    ],
                )

                async def on_select(inter: Interaction):
                    if not await check(inter):
                        return
                    state["selected"] = [int(x) for x in (inter.data or {}).get("values", [])]
                    await inter.response.edit_message(view=build())

                select.callback = on_select
                c.add_item(ActionRow(select))
                too_many = len(state["selected"]) > available
                if too_many:
                    c.add_item(TextDisplay(
                        f"-# ⚠️ Pas assez de remplaçants : sélectionne au plus **{available}** gagnant(s)."
                    ))
                confirm = Button(
                    label=f"Remplacer {len(state['selected'])} gagnant(s)",
                    style=ButtonStyle.danger, emoji="🔄",
                    disabled=(not state["selected"]) or too_many,
                )

                async def on_confirm(inter: Interaction):
                    await do_reroll(inter, list(state["selected"]))

                confirm.callback = on_confirm
                c.add_item(ActionRow(confirm, back))
            else:
                draw = Button(label="Tirer les gagnants", style=ButtonStyle.danger, emoji="🎲")

                async def on_draw(inter: Interaction):
                    await do_reroll(inter, None)

                draw.callback = on_draw
                c.add_item(TextDisplay("-# Ce giveaway n'a aucun gagnant : un nouveau tirage complet sera effectué."))
                c.add_item(ActionRow(draw, back))
            v.add_item(c)
            return v

        await interaction.response.edit_message(view=build())
    return cb


def _cb_view_participants(gid, guild, owner_id, is_gold_guild):
    check = _guard(owner_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        if not is_gold_guild:
            from utils.boutique.gold_manager import send_gold_error
            await send_gold_error(interaction)
            return

        participants = await get_participants(gid)

        # Bouton retour à la vue manage
        async def on_back(back_inter: Interaction):
            fresh = await get_giveaway(gid)
            if fresh is None:
                # Le giveaway a été supprimé entre-temps
                await back_inter.response.edit_message(
                    view=error_container("Giveaway **introuvable** (supprimé ?).")
                )
                return
            new_view = await create_manage_view(fresh, guild, owner_id, is_gold_guild)
            await back_inter.response.edit_message(view=new_view)
        btn_back = Button(label="Retour", style=ButtonStyle.secondary, emoji="↩️")
        btn_back.callback = on_back

        view = LayoutView(timeout=300)
        c = system_container("giveaway")
        c.add_item(TextDisplay(f"# 👥 Participants · `{gid}`"))
        c.add_item(TextDisplay(f"-# Total : **{len(participants)}** · ✨ Gold+"))
        c.add_item(Separator())

        if not participants:
            c.add_item(TextDisplay("-# 🤷 Aucun participant pour l'instant."))
        else:
            lines = [f"-# 👤 <@{uid}>" for uid in participants]
            text = "\n".join(lines)
            # Discord limite ~4000 chars sur un TextDisplay
            if len(text) > 3500:
                text = "\n".join(lines[:150]) + f"\n-# *...et {len(lines) - 150} autre(s)*"
            c.add_item(TextDisplay(text))

        c.add_item(Separator())
        c.add_item(ActionRow(btn_back))
        c.add_item(Separator())
        c.add_item(TextDisplay("-# GuideOn Studio · ✨ Gold+"))
        view.add_item(c)
        await interaction.response.edit_message(view=view)
    return cb


def _cb_delete(gid, guild, owner_id, is_gold_guild):
    check = _guard(owner_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def on_submit(inter: Interaction, value: str):
            if value.strip().upper() != "SUPPRIMER":
                await inter.response.send_message(
                    view=error_container("Confirmation invalide. Tape `SUPPRIMER` exactement."),
                    ephemeral=True,
                )
                return
            await inter.response.defer(ephemeral=True)
            data = await get_giveaway(gid)
            if data is not None:
                # Supprimer le message public
                ch = guild.get_channel(data["channel_id"])
                if ch is not None and data.get("message_id"):
                    try:
                        await ch.get_partial_message(data["message_id"]).delete()
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass
                nb = await count_participants(gid)
                await delete_giveaway(gid)
                # La suppression efface participants et gagnants : on garde
                # au moins une trace dans les logs (audit n°13).
                await log_action(
                    guild.id, inter.user.id, "Giveaway supprimé", data,
                    f"{'Terminé' if data['ended'] else 'En cours'} · {nb} participant(s) · "
                    f"gagnant(s) : {' '.join(f'<@{w}>' for w in data.get('winners') or []) or 'aucun'}",
                )
            await inter.followup.send(
                view=success_container(f"Giveaway `{gid}` supprimé."),
                ephemeral=True,
            )
            # Supprimer le panel manage aussi
            try:
                await inter.delete_original_response()
            except (discord.NotFound, discord.HTTPException):
                pass

        modal = TextModal(
            title="🗑️ Supprimer le giveaway",
            label="Tape SUPPRIMER pour confirmer",
            placeholder="SUPPRIMER",
            default="",
            min_length=1, max_length=10,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


# ======================================================
# ========= COMPAT COMMANDE : GiveawayManageView =======
# ======================================================

class GiveawayManageView:
    @classmethod
    async def create(cls, giveaway_data: dict, guild: discord.Guild,
                     owner_id: int, is_gold_guild: bool) -> LayoutView:
        return await create_manage_view(giveaway_data, guild, owner_id, is_gold_guild)
