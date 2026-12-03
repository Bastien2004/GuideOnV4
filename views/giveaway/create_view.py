"""
views/giveaway/create_view.py — Wizard de création de giveaway.

Construit un LayoutView avec 4 sections obligatoires (prix, durée, gagnants,
salon), un menu déroulant des prérequis optionnels (rôle requis, rôle
interdit, invitations minimum, ancienneté serveur, âge du compte Discord),
les participations bonus, puis un bouton "Lancer" actif uniquement si les
obligatoires sont remplis.

ctx : dict mutable partagé entre la vue et ses callbacks. Clés :
    prize: str | None
    duration_seconds: int | None
    winners_count: int | None
    channel_id: int | None
    requirements: dict  # role_id, min_invites, min_server_age_days, forbidden_role_id,
                        # min_account_age_days (2026-12-01)
    bonus_entries: list # [{"role_id": int, "extra": int}] (2026-12-01)
    launching: bool     # anti double-clic sur "Lancer" (2026-12-01)
"""
from __future__ import annotations

import logging
import re
from typing import Optional

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, Container, LayoutView, Section, Select, Separator, TextDisplay

from utils.container_universel import error_container, success_container
from utils.giveaway_logic import safe_mentions
from utils.managers.giveaway_manager import (
    MAX_BONUS_EXTRA,
    MAX_BONUS_ROLES,
    MAX_WINNERS_GOLD,
    create_giveaway,
    delete_giveaway,
    get_giveaway,
    max_winners,
    set_message_id,
    winners_limit_message,
)
from views._components.channel_select import ChannelSelect
from views._components.role_select import RoleSelect
from views._components.text_modal import TextModal
from views.giveaway.panel_view import build_giveaway_panel

log = logging.getLogger(__name__)

# Limites raisonnables (cohérentes avec le V3)
MIN_DURATION = 10            # 10 secondes
MAX_DURATION = 365 * 86400   # 1 an
# Limite absolue (Gold+) ; la limite réelle dépend du serveur : voir
# giveaway_manager.max_winners() — 15, ou 25 pour un serveur Gold+.
MAX_WINNERS = MAX_WINNERS_GOLD
MAX_PRIZE_LENGTH = 500
MAX_MIN_INVITES = 10_000
MAX_SERVER_AGE_DAYS = 3650   # 10 ans
MAX_ACCOUNT_AGE_DAYS = 3650  # 10 ans


# ======================================================
# =================== HELPERS ==========================
# ======================================================

def parse_duration(s: str) -> int:
    """Convertit '1d2h30m15s' en secondes. Retourne 0 si invalide/vide."""
    total = 0
    for val, unit in re.findall(r"(\d+)([dhms])", s.strip().lower()):
        v = int(val)
        if unit == "d":   total += v * 86400
        elif unit == "h": total += v * 3600
        elif unit == "m": total += v * 60
        elif unit == "s": total += v
    return total


def fmt_duration(seconds: int) -> str:
    """Formate des secondes en '1j 2h 30m'."""
    d, r = divmod(int(seconds), 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    parts = []
    if d: parts.append(f"{d}j")
    if h: parts.append(f"{h}h")
    if m: parts.append(f"{m}m")
    if s: parts.append(f"{s}s")
    return " ".join(parts) if parts else "0s"


def _check_complete(ctx: dict) -> tuple[bool, list[str]]:
    missing = []
    if not ctx.get("prize"):            missing.append("Prix")
    if not ctx.get("duration_seconds"): missing.append("Durée")
    if not ctx.get("winners_count"):    missing.append("Gagnants")
    if not ctx.get("channel_id"):       missing.append("Salon")
    return (len(missing) == 0, missing)


def _fmt_channel(guild: discord.Guild, channel_id: Optional[int]) -> str:
    if not channel_id:
        return "`Non défini`"
    ch = guild.get_channel(channel_id)
    return ch.mention if ch else "`Salon introuvable`"


def _fmt_role(guild: discord.Guild, role_id: Optional[int]) -> str:
    if not role_id:
        return "`Aucun`"
    r = guild.get_role(role_id)
    return r.mention if r else "`Rôle introuvable`"


async def _rerender(interaction: Interaction, guild: discord.Guild, ctx: dict,
                    author_id: int, locked: bool = False):
    new_view = await create_giveaway_setup_view(guild, ctx, author_id, locked=locked)
    if interaction.response.is_done():
        await interaction.edit_original_response(view=new_view)
    else:
        await interaction.response.edit_message(view=new_view)


def _guard(author_id: int):
    async def check(interaction: Interaction) -> bool:
        if interaction.user.id != author_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** peut utiliser ce menu."),
                ephemeral=True,
            )
            return False
        return True
    return check


# ======================================================
# =============== VUE PRINCIPALE =======================
# ======================================================

async def create_giveaway_setup_view(
    guild: discord.Guild, ctx: dict, author_id: int, locked: bool = False
) -> LayoutView:
    """Construit le wizard. `locked=True` désactive tous les boutons (après lancement)."""
    view = LayoutView(timeout=600)
    container = Container()

    is_complete, missing = _check_complete(ctx)
    req = ctx.get("requirements") or {}

    if locked:
        status = "✅ Giveaway lancé — cette fenêtre est terminée."
    elif is_complete:
        status = "✅ Prêt à être lancé"
    else:
        status = f"⚠️ Manquant : {', '.join(missing)}"

    container.add_item(TextDisplay("# 🎉 Créer un giveaway"))
    container.add_item(TextDisplay(f"-# {status}"))
    container.add_item(Separator())

    # ─── 🏆 Prix ──────────────────────────────────────
    prize_display = ctx.get("prize") or "`Non défini`"
    btn_prize = Button(emoji="✏️", style=ButtonStyle.secondary, disabled=locked)
    btn_prize.callback = _cb_prize(guild, ctx, author_id)
    container.add_item(Section(
        TextDisplay(f"### 🏆 Prix à gagner\n**{prize_display}**"),
        accessory=btn_prize,
    ))

    # ─── ⏱️ Durée ────────────────────────────────────
    dur_display = fmt_duration(ctx["duration_seconds"]) if ctx.get("duration_seconds") else "`Non défini`"
    btn_dur = Button(emoji="✏️", style=ButtonStyle.secondary, disabled=locked)
    btn_dur.callback = _cb_duration(guild, ctx, author_id)
    container.add_item(Section(
        TextDisplay(f"### ⏱️ Durée\n**{dur_display}**"),
        accessory=btn_dur,
    ))

    # ─── 👥 Gagnants ─────────────────────────────────
    win_display = str(ctx["winners_count"]) if ctx.get("winners_count") else "`Non défini`"
    btn_win = Button(emoji="✏️", style=ButtonStyle.secondary, disabled=locked)
    btn_win.callback = _cb_winners(guild, ctx, author_id)
    container.add_item(Section(
        TextDisplay(f"### 👥 Nombre de gagnants\n**{win_display}**"),
        accessory=btn_win,
    ))

    # ─── 📢 Salon ─────────────────────────────────────
    ch_display = _fmt_channel(guild, ctx.get("channel_id"))
    btn_ch = Button(emoji="✏️", style=ButtonStyle.secondary, disabled=locked)
    btn_ch.callback = _cb_channel(guild, ctx, author_id)
    container.add_item(Section(
        TextDisplay(f"### 📢 Salon d'envoi\n**{ch_display}**"),
        accessory=btn_ch,
    ))

    # ─── 📋 Prérequis : un menu déroulant (2026-12-02, Paul) au lieu d'une
    # ligne de 5 boutons. Le récapitulatif n'affiche que les prérequis
    # actifs ; le menu indique la valeur actuelle de chacun. ─────────────
    container.add_item(Separator())
    active = _active_requirement_lines(guild, req)
    container.add_item(TextDisplay(
        "### 📋 Prérequis *(optionnel)*\n"
        + ("\n".join(active) if active else "-# Aucun prérequis : tout le monde peut participer.")
    ))
    req_menu = Select(
        placeholder="📋 Ajouter ou modifier un prérequis…",
        min_values=1, max_values=1,
        options=_requirement_options(guild, req),
        disabled=locked,
    )
    req_menu.callback = _cb_requirements_menu(guild, ctx, author_id)
    container.add_item(ActionRow(req_menu))

    bonus = ctx.get("bonus_entries") or []
    bonus_lines = "\n".join(
        f"• {_fmt_role(guild, b['role_id'])} : **+{b['extra']}**" for b in bonus
    ) or "`Aucune`"
    btn_bonus = Button(emoji="✏️", style=ButtonStyle.secondary, disabled=locked)
    btn_bonus.callback = _cb_bonus(guild, ctx, author_id)
    container.add_item(Section(
        TextDisplay(
            "### 🍀 Participations bonus *(optionnel)*\n"
            "-# Un rôle donne des chances supplémentaires au tirage.\n" + bonus_lines
        ),
        accessory=btn_bonus,
    ))

    container.add_item(Separator())

    # ─── 🚀 Lancer ───────────────────────────────────
    btn_launch = Button(
        label="Lancer le giveaway",
        style=ButtonStyle.success,
        emoji="🚀",
        disabled=(locked or not is_complete or ctx.get("launching", False)),
    )
    btn_launch.callback = _cb_launch(guild, ctx, author_id)
    container.add_item(ActionRow(btn_launch))

    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


# ======================================================
# ================ MENU DES PRÉREQUIS ==================
# ======================================================

# clé → (libellé, emoji). L'ordre est celui du menu.
REQUIREMENT_FIELDS: dict[str, tuple[str, str]] = {
    "role_id": ("Rôle requis", "🎭"),
    "forbidden_role_id": ("Rôle interdit", "🚫"),
    "min_invites": ("Invitations minimum", "📨"),
    "min_server_age_days": ("Ancienneté sur le serveur", "📅"),
    "min_account_age_days": ("Âge du compte Discord", "🪪"),
}
_ROLE_KEYS = ("role_id", "forbidden_role_id")
_CLEAR_ALL = "__clear_all__"


def _requirement_value_text(guild: discord.Guild, key: str, value, *, plain: bool) -> Optional[str]:
    """Valeur lisible d'un prérequis (None s'il n'est pas défini). `plain`
    : texte brut pour la description d'une option de menu (pas de mention)."""
    if not value:
        return None
    if key in _ROLE_KEYS:
        role = guild.get_role(value)
        if role is None:
            return "Rôle introuvable"
        return f"@{role.name}" if plain else role.mention
    if key == "min_invites":
        return f"{value} invitation(s)"
    return f"{value} jour(s)"


def _active_requirement_lines(guild: discord.Guild, req: dict) -> list[str]:
    lines = []
    for key, (label, emoji) in REQUIREMENT_FIELDS.items():
        text = _requirement_value_text(guild, key, req.get(key), plain=False)
        if text is not None:
            lines.append(f"{emoji} **{label} :** {text}")
    return lines


def _requirement_options(guild: discord.Guild, req: dict) -> list[SelectOption]:
    options = []
    for key, (label, emoji) in REQUIREMENT_FIELDS.items():
        text = _requirement_value_text(guild, key, req.get(key), plain=True)
        description = f"Actuel : {text}" if text is not None else "Non défini"
        options.append(SelectOption(label=label, value=key, emoji=emoji, description=description[:100]))
    if any(req.get(k) for k in REQUIREMENT_FIELDS):
        options.append(SelectOption(
            label="Retirer tous les prérequis", value=_CLEAR_ALL, emoji="🗑️",
            description="Tout le monde pourra participer",
        ))
    return options


def _cb_number_panel(guild, ctx, author_id, key: str, title: str, label: str,
                     max_value: int, validate=None, help_text: str = ""):
    """Petit panneau d'édition d'un prérequis chiffré : Définir / Retirer /
    Retour. Passer par un panneau (plutôt qu'ouvrir directement la fenêtre
    de saisie depuis le menu) remet le menu à zéro : sinon, après une
    fenêtre fermée sans valider, le menu restait sur l'option choisie et
    Discord n'envoie rien si on la re-sélectionne. Permet aussi de retirer
    la condition d'invitations même si le suivi a été désactivé entre-temps
    (point relevé dans l'audit final)."""
    check = _guard(author_id)
    edit_cb = _cb_number(guild, ctx, author_id, key, title, label, max_value=max_value, validate=validate)
    field_label, emoji = REQUIREMENT_FIELDS[key]

    async def on_clear(inter: Interaction):
        if not await check(inter):
            return
        ctx.setdefault("requirements", {})[key] = None
        await _rerender(inter, guild, ctx, author_id)

    async def on_back(inter: Interaction):
        if not await check(inter):
            return
        await _rerender(inter, guild, ctx, author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        current = (ctx.get("requirements") or {}).get(key)
        text = _requirement_value_text(guild, key, current, plain=False)
        view = LayoutView(timeout=300)
        c = Container()
        c.add_item(TextDisplay(f"# {emoji} {field_label}"))
        if help_text:
            c.add_item(TextDisplay(f"-# {help_text}"))
        c.add_item(Separator())
        c.add_item(TextDisplay(f"**Actuel :** {text or '`Non défini`'}"))
        btn_edit = Button(label="Modifier" if current else "Définir", style=ButtonStyle.primary, emoji="✏️")
        btn_edit.callback = edit_cb
        btn_clear = Button(label="Retirer", style=ButtonStyle.danger, emoji="🗑️", disabled=not current)
        btn_clear.callback = on_clear
        btn_back = Button(label="Retour", style=ButtonStyle.secondary, emoji="↩️")
        btn_back.callback = on_back
        c.add_item(ActionRow(btn_edit, btn_clear, btn_back))
        view.add_item(c)
        await interaction.response.edit_message(view=view)
    return cb


def _cb_requirements_menu(guild, ctx, author_id):
    """Menu des prérequis : ouvre l'éditeur du prérequis choisi (sélecteur de
    rôle ou fenêtre de saisie), ou les retire tous."""
    check = _guard(author_id)
    editors = {
        "role_id": _cb_role(guild, ctx, author_id, "role_id", "rôle requis"),
        "forbidden_role_id": _cb_role(guild, ctx, author_id, "forbidden_role_id", "rôle interdit"),
        "min_invites": _cb_number_panel(
            guild, ctx, author_id, "min_invites",
            "Min invitations", "Nombre minimum d'invitations",
            max_value=MAX_MIN_INVITES, validate=_validate_invites_enabled,
            help_text="Le membre doit avoir au moins ce nombre d'invitations (système d'invitations du serveur).",
        ),
        "min_server_age_days": _cb_number_panel(
            guild, ctx, author_id, "min_server_age_days",
            "Ancienneté serveur", "Ancienneté minimum sur le serveur (en jours)",
            max_value=MAX_SERVER_AGE_DAYS,
            help_text="Le membre doit être sur le serveur depuis au moins ce nombre de jours.",
        ),
        "min_account_age_days": _cb_number_panel(
            guild, ctx, author_id, "min_account_age_days",
            "Âge du compte Discord", "Âge minimum du compte Discord (en jours)",
            max_value=MAX_ACCOUNT_AGE_DAYS,
            help_text="Le compte Discord du membre doit avoir été créé depuis au moins ce nombre de jours.",
        ),
    }

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        values = (interaction.data or {}).get("values") or []
        choice = values[0] if values else None
        if choice == _CLEAR_ALL:
            ctx["requirements"] = {k: None for k in REQUIREMENT_FIELDS}
            await _rerender(interaction, guild, ctx, author_id)
            return
        editor = editors.get(choice)
        if editor is None:
            await _rerender(interaction, guild, ctx, author_id)
            return
        await editor(interaction)
    return cb


# ======================================================
# ===================== CALLBACKS ======================
# ======================================================

def _cb_prize(guild, ctx, author_id):
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            if not value:
                await inter.response.send_message(
                    view=error_container("Le prix ne peut pas être **vide**."),
                    ephemeral=True,
                )
                return
            if len(value) > MAX_PRIZE_LENGTH:
                await inter.response.send_message(
                    view=error_container(f"Le prix doit faire **moins de {MAX_PRIZE_LENGTH}** caractères."),
                    ephemeral=True,
                )
                return
            ctx["prize"] = value
            await _rerender(inter, guild, ctx, author_id)
        modal = TextModal(
            title="🏆 Prix à gagner",
            label="Quel est le prix ?",
            placeholder="Ex : Nitro classique 1 mois",
            default=ctx.get("prize") or "",
            min_length=1, max_length=MAX_PRIZE_LENGTH,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_duration(guild, ctx, author_id):
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        async def on_submit(inter: Interaction, value: str):
            secs = parse_duration(value)
            if secs <= 0:
                await inter.response.send_message(
                    view=error_container(
                        "Format invalide. Utilise des unités : `d` (jours), "
                        "`h` (heures), `m` (minutes), `s` (secondes).\n"
                        "*Exemples :* `1d`, `2h30m`, `45m`"
                    ),
                    ephemeral=True,
                )
                return
            if secs < MIN_DURATION:
                await inter.response.send_message(
                    view=error_container(f"Durée minimum : **{MIN_DURATION} secondes**."),
                    ephemeral=True,
                )
                return
            if secs > MAX_DURATION:
                await inter.response.send_message(
                    view=error_container("Durée maximum : **1 an**."),
                    ephemeral=True,
                )
                return
            ctx["duration_seconds"] = secs
            await _rerender(inter, guild, ctx, author_id)
        current = fmt_duration(ctx["duration_seconds"]) if ctx.get("duration_seconds") else ""
        modal = TextModal(
            title="⏱️ Durée du giveaway",
            label="Durée (ex: 1d2h30m)",
            placeholder="1d, 2h30m, 45m, 1h…",
            default=current,
            min_length=2, max_length=20,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_winners(guild, ctx, author_id):
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        async def on_submit(inter: Interaction, value: str):
            try:
                n = int(value.strip())
            except ValueError:
                await inter.response.send_message(
                    view=error_container("Le nombre de gagnants doit être un **entier**."),
                    ephemeral=True,
                )
                return
            if n < 1:
                await inter.response.send_message(
                    view=error_container("Il faut au moins **1 gagnant**."),
                    ephemeral=True,
                )
                return
            if n > max_winners(guild.id):
                await inter.response.send_message(
                    view=error_container(winners_limit_message(guild.id)),
                    ephemeral=True,
                )
                return
            ctx["winners_count"] = n
            await _rerender(inter, guild, ctx, author_id)
        modal = TextModal(
            title="👥 Nombre de gagnants",
            label=f"Combien de gagnants ? (max {max_winners(guild.id)})",
            placeholder="1, 2, 5…",
            default=str(ctx["winners_count"]) if ctx.get("winners_count") else "1",
            min_length=1, max_length=3,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_channel(guild, ctx, author_id):
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def on_select(sel: Interaction, channel_id: int):
            ch = sel.guild.get_channel(channel_id)
            if ch is None:
                await sel.response.send_message(
                    view=error_container("Salon **introuvable**."), ephemeral=True,
                )
                return
            me = sel.guild.me
            if me is not None and not ch.permissions_for(me).send_messages:
                await sel.response.send_message(
                    view=error_container(
                        f"Je n'ai **pas la permission** d'écrire dans {ch.mention}."
                    ),
                    ephemeral=True,
                )
                return
            ctx["channel_id"] = channel_id
            new_view = await create_giveaway_setup_view(guild, ctx, author_id)
            await sel.response.edit_message(view=new_view)

        async def on_cancel(cancel_inter: Interaction):
            new_view = await create_giveaway_setup_view(guild, ctx, author_id)
            await cancel_inter.response.edit_message(view=new_view)

        select = ChannelSelect(
            placeholder="Sélectionner un salon",
            on_select=on_select,
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )
        btn_cancel = Button(label="Annuler", style=ButtonStyle.secondary, emoji="↩️")
        btn_cancel.callback = on_cancel

        temp = LayoutView(timeout=120)
        c = Container()
        c.add_item(TextDisplay("# 📢 Choisir le salon d'envoi"))
        c.add_item(TextDisplay("-# Le giveaway sera publié dans ce salon."))
        c.add_item(Separator())
        c.add_item(ActionRow(select))
        c.add_item(Separator())
        c.add_item(ActionRow(btn_cancel))
        temp.add_item(c)
        await interaction.response.edit_message(view=temp)
    return cb


def _cb_role(guild, ctx, author_id, key: str, label: str):
    """Callback pour role_id ou forbidden_role_id."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def back_to_wizard(inter: Interaction):
            new_view = await create_giveaway_setup_view(guild, ctx, author_id)
            await inter.response.edit_message(view=new_view)

        async def on_select(sel: Interaction, role_ids: list[int]):
            if not role_ids:
                return
            role_id = role_ids[0]
            role = sel.guild.get_role(role_id)
            if role is None:
                await sel.response.send_message(
                    view=error_container("Rôle **introuvable**."), ephemeral=True,
                )
                return
            if role.is_default():
                await sel.response.send_message(
                    view=error_container("Le rôle **@everyone** ne peut pas être utilisé."),
                    ephemeral=True,
                )
                return
            ctx.setdefault("requirements", {})[key] = role_id
            new_view = await create_giveaway_setup_view(guild, ctx, author_id)
            await sel.response.edit_message(view=new_view)

        async def on_clear(clear_inter: Interaction):
            ctx.setdefault("requirements", {})[key] = None
            new_view = await create_giveaway_setup_view(guild, ctx, author_id)
            await clear_inter.response.edit_message(view=new_view)

        select = RoleSelect(
            placeholder=f"Sélectionner un {label}",
            on_select=on_select,
            min_values=1, max_values=1,
        )
        btn_cancel = Button(label="Annuler", style=ButtonStyle.secondary, emoji="↩️")
        btn_cancel.callback = back_to_wizard

        temp = LayoutView(timeout=120)
        c = Container()
        c.add_item(TextDisplay(f"# 🎭 Choisir le **{label}**"))
        c.add_item(Separator())
        c.add_item(ActionRow(select))
        c.add_item(Separator())
        # Si déjà défini, bouton de retrait + Annuler
        if ctx.get("requirements", {}).get(key):
            btn_clear = Button(label="Retirer ce rôle", style=ButtonStyle.danger, emoji="🗑️")
            btn_clear.callback = on_clear
            c.add_item(ActionRow(btn_clear, btn_cancel))
        else:
            c.add_item(ActionRow(btn_cancel))
        temp.add_item(c)
        await interaction.response.edit_message(view=temp)
    return cb


def _cb_number(guild, ctx, author_id, key: str, title: str, label: str,
               max_value: int, validate=None):
    """Callback générique pour min_invites, min_server_age_days et
    min_account_age_days. `validate(guild)` peut renvoyer un message
    d'erreur qui empêche de définir la condition."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        if validate is not None:
            problem = await validate(guild)
            if problem is not None:
                await interaction.response.send_message(view=error_container(problem), ephemeral=True)
                return
        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            # Vide → on retire la condition
            if not value or value == "0":
                ctx.setdefault("requirements", {})[key] = None
                await _rerender(inter, guild, ctx, author_id)
                return
            try:
                n = int(value)
            except ValueError:
                await inter.response.send_message(
                    view=error_container("La valeur doit être un **nombre entier**."),
                    ephemeral=True,
                )
                return
            if n < 0:
                await inter.response.send_message(
                    view=error_container("La valeur doit être **positive**."),
                    ephemeral=True,
                )
                return
            if n > max_value:
                await inter.response.send_message(
                    view=error_container(f"Maximum : **{max_value}**."),
                    ephemeral=True,
                )
                return
            ctx.setdefault("requirements", {})[key] = n
            await _rerender(inter, guild, ctx, author_id)
        current = ctx.get("requirements", {}).get(key)
        modal = TextModal(
            title=f"📝 {title}",
            label=label,
            placeholder="Laisse vide ou 0 pour retirer",
            default=str(current) if current else "",
            min_length=0, max_length=6,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


async def _validate_invites_enabled(guild: discord.Guild) -> Optional[str]:
    """La condition "invitations minimum" n'a de sens que si le suivi des
    invitations est actif : sinon les compteurs sont figés et plus personne
    ne pourrait participer (audit n°8)."""
    try:
        from utils.managers.invite_manager import load_invite_config
        cfg = await load_invite_config(guild.id)
    except Exception:
        log.exception("[Giveaway] Lecture de la config d'invitations impossible (guild=%s)", guild.id)
        return "Impossible de vérifier le système d'invitations pour le moment."
    if not cfg.get("enabled"):
        return (
            "Le **suivi des invitations** est désactivé sur ce serveur : cette condition "
            "bloquerait tout le monde.\n-# Active-le avec `/invite config` pour l'utiliser."
        )
    return None


def _cb_bonus(guild, ctx, author_id):
    """Éditeur des participations bonus par rôle."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.edit_message(view=_bonus_editor(guild, ctx, author_id))
    return cb


def _bonus_editor(guild: discord.Guild, ctx: dict, author_id: int) -> LayoutView:
    check = _guard(author_id)
    bonus: list = ctx.setdefault("bonus_entries", [])

    view = LayoutView(timeout=300)
    c = Container()
    c.add_item(TextDisplay("# 🍀 Participations bonus"))
    c.add_item(TextDisplay(
        f"-# Choisis un rôle puis le nombre de participations **en plus** (1 à {MAX_BONUS_EXTRA}). "
        f"Un membre cumule les bonus de tous ses rôles. Maximum {MAX_BONUS_ROLES} rôles."
    ))
    c.add_item(Separator())
    lines = "\n".join(f"• {_fmt_role(guild, b['role_id'])} : **+{b['extra']}**" for b in bonus) or "-# Aucune pour l'instant."
    c.add_item(TextDisplay(lines))
    c.add_item(Separator())

    async def on_select(sel: Interaction, role_ids: list[int]):
        if not await check(sel):
            return
        if not role_ids:
            return
        role = sel.guild.get_role(role_ids[0])
        if role is None or role.is_default():
            await sel.response.send_message(view=error_container("Choisis un autre rôle que **@everyone**."), ephemeral=True)
            return
        existing = next((b for b in bonus if b["role_id"] == role.id), None)
        if existing is None and len(bonus) >= MAX_BONUS_ROLES:
            await sel.response.send_message(
                view=error_container(f"Maximum **{MAX_BONUS_ROLES}** rôles bonus."), ephemeral=True,
            )
            return

        async def on_submit(inter: Interaction, value: str):
            try:
                n = int(value.strip())
            except ValueError:
                await inter.response.send_message(view=error_container("Entre un **nombre entier**."), ephemeral=True)
                return
            if not 1 <= n <= MAX_BONUS_EXTRA:
                await inter.response.send_message(
                    view=error_container(f"Entre **1** et **{MAX_BONUS_EXTRA}**."), ephemeral=True,
                )
                return
            if existing is not None:
                existing["extra"] = n
            else:
                bonus.append({"role_id": role.id, "extra": n})
            await inter.response.edit_message(view=_bonus_editor(guild, ctx, author_id))

        await sel.response.send_modal(TextModal(
            title="🍀 Participations bonus",
            label=f"Participations en plus pour {role.name}"[:45],
            placeholder="1",
            default=str(existing["extra"]) if existing else "1",
            min_length=1, max_length=2,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        ))

    c.add_item(ActionRow(RoleSelect(
        placeholder="Ajouter / modifier un rôle bonus",
        on_select=on_select, min_values=1, max_values=1,
    )))

    async def on_clear(inter: Interaction):
        if not await check(inter):
            return
        bonus.clear()
        await inter.response.edit_message(view=_bonus_editor(guild, ctx, author_id))

    async def on_back(inter: Interaction):
        if not await check(inter):
            return
        await inter.response.edit_message(view=await create_giveaway_setup_view(guild, ctx, author_id))

    btn_clear = Button(label="Tout retirer", style=ButtonStyle.danger, emoji="🗑️", disabled=not bonus)
    btn_clear.callback = on_clear
    btn_back = Button(label="Retour", style=ButtonStyle.secondary, emoji="↩️")
    btn_back.callback = on_back
    c.add_item(ActionRow(btn_clear, btn_back))
    view.add_item(c)
    return view


def _cb_launch(guild, ctx, author_id):
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        is_complete, missing = _check_complete(ctx)
        if not is_complete:
            await interaction.response.send_message(
                view=error_container(f"Manquant : {', '.join(missing)}"),
                ephemeral=True,
            )
            return
        # Anti double-clic : posé AVANT le premier await, donc un second clic
        # arrivant pendant la création est refusé (audit n°11).
        if ctx.get("launching") or ctx.get("launched"):
            await interaction.response.send_message(
                view=error_container("Ce giveaway est **déjà en cours de lancement**."),
                ephemeral=True,
            )
            return
        ctx["launching"] = True
        try:
            await interaction.response.defer(ephemeral=True)
            await _finalize_giveaway(interaction, guild, ctx, author_id)
        finally:
            ctx["launching"] = False
    return cb


# ======================================================
# ================== FINALISATION ======================
# ======================================================

async def _finalize_giveaway(
    interaction: Interaction, guild: discord.Guild, ctx: dict, author_id: int
):
    """Crée le giveaway en DB, envoie le panel, met à jour avec le message_id."""
    channel = guild.get_channel(ctx["channel_id"])
    if not channel or not isinstance(channel, discord.TextChannel):
        await interaction.followup.send(
            view=error_container("Salon **invalide ou introuvable**."),
            ephemeral=True,
        )
        return
    me = guild.me
    if me is None or not channel.permissions_for(me).send_messages:
        await interaction.followup.send(
            view=error_container(f"Je n'ai pas la permission d'écrire dans {channel.mention}."),
            ephemeral=True,
        )
        return

    requirements = {
        k: v for k, v in (ctx.get("requirements") or {}).items() if v
    }
    if requirements.get("min_invites"):
        problem = await _validate_invites_enabled(guild)
        if problem is not None:
            await interaction.followup.send(view=error_container(problem), ephemeral=True)
            return

    # 1) Créer l'entrée DB (message_id=None pour l'instant)
    try:
        gid = await create_giveaway(
            guild_id=guild.id,
            channel_id=channel.id,
            host_id=author_id,
            prize=ctx["prize"],
            winners_count=ctx["winners_count"],
            duration_seconds=ctx["duration_seconds"],
            requirements=requirements,
            bonus_entries=ctx.get("bonus_entries") or [],
        )
    except ValueError as exc:
        # Ex. : nombre de gagnants au-dessus de la limite (statut Gold+
        # perdu entre-temps).
        await interaction.followup.send(view=error_container(str(exc)), ephemeral=True)
        return
    except Exception:
        log.exception("Échec création giveaway DB")
        await interaction.followup.send(
            view=error_container("Erreur lors de la **création** du giveaway."),
            ephemeral=True,
        )
        return

    # 2) Envoyer le panel à partir des données ENREGISTRÉES (même heure de
    # fin qu'en base, mode bouton, participations bonus).
    panel_data = await get_giveaway(gid)
    panel_data["participants_count"] = 0

    try:
        # Aucune notification depuis le panneau, même si le prix contient
        # @everyone ou une mention de rôle (audit n°9).
        msg = await channel.send(
            view=build_giveaway_panel(panel_data, guild),
            allowed_mentions=safe_mentions([]),
        )
    except discord.Forbidden:
        # Rollback : supprime le giveaway créé en DB
        await delete_giveaway(gid)
        await interaction.followup.send(
            view=error_container(f"Permission refusée d'écrire dans {channel.mention}."),
            ephemeral=True,
        )
        return
    except discord.HTTPException as e:
        await delete_giveaway(gid)
        await interaction.followup.send(
            view=error_container(f"Erreur Discord : `{e}`"),
            ephemeral=True,
        )
        return

    # 3) Enregistrer message_id
    await set_message_id(gid, msg.id)
    ctx["launched"] = True

    # 4) Verrouiller le wizard et notifier
    locked_view = await create_giveaway_setup_view(guild, ctx, author_id, locked=True)
    try:
        await interaction.edit_original_response(view=locked_view)
    except (discord.NotFound, discord.HTTPException):
        pass

    await interaction.followup.send(
        view=success_container(
            f"Giveaway lancé !\n"
            f"-# **Prix :** {ctx['prize']}\n"
            f"-# **Salon :** {channel.mention}\n"
            f"-# **ID :** `{gid}`\n\n"
            f"Utilise `/giveaway manage {gid}` pour gérer ce giveaway."
        ),
        ephemeral=True,
    )


# ======================================================
# ========== COMPAT COMMANDE : GiveawayCreateView ======
# ======================================================

class GiveawayCreateView:
    @classmethod
    async def create(cls, guild: discord.Guild, author_id: int) -> LayoutView:
        ctx = {
            "prize": None,
            "duration_seconds": None,
            "winners_count": None,
            "channel_id": None,
            "requirements": {
                "role_id": None,
                "min_invites": None,
                "min_server_age_days": None,
                "forbidden_role_id": None,
                "min_account_age_days": None,
            },
            "bonus_entries": [],
        }
        return await create_giveaway_setup_view(guild, ctx, author_id)