"""
views/eco/articles_view.py — Gestion des articles de la boutique (/eco articles, admin).

Écran principal : liste des articles (visible / masqué / incomplet), menu
« Modifier un article » et menu « Ajouter un article » (choix du type,
puis fenêtre de saisie). Un nouvel article est créé MASQUÉ : l'admin
règle le rôle, le stock, etc. dans l'éditeur, puis clique « Publier ».

Éditeur d'un article : infos (nom, prix, emoji, description, durée),
réglage propre au type (rôle donné, multiplicateur du boost, objet
utilisable ou non), stock, limite par membre, rôle requis, publier /
masquer, supprimer. Chaque modification est journalisée dans le salon des
logs économie.
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Optional

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, Container, Section, Select, Separator, TextDisplay

from utils.container_universel import error_container
from utils.perm_admin import is_admin
from utils.managers.eco_log_manager import log_shop_change
from utils.managers.eco_manager import EcoError, load_eco_config, money
from utils.managers.eco_shop_manager import (
    MAX_PER_MEMBER,
    MAX_PRICE,
    MAX_STOCK,
    MULTIPLIERS,
    TYPE_LABELS,
    create_item,
    delete_item,
    format_item_duration,
    get_item,
    item_problem,
    list_items,
    max_items,
    normalize_description,
    normalize_emoji,
    normalize_name,
    parse_int,
    parse_item_duration,
    select_emoji,
    shop_role_problem,
    update_item,
)

from views._components.base_view import BaseLayoutView
from views._components.role_select import RoleSelect
from views.eco.shop_common import item_effect, item_title, role_text, safe_text

log = logging.getLogger(__name__)

EMOJI_EDIT = "<:modifier:1495444144712192003>"
EMOJI_SUPP = "<:supprimer:1495444051623809075>"
EMOJI_BACK = "<:retour:1515658955190308995>"
EMOJI_VALIDER = "<:valider:1495444292867723284>"
EMOJI_ANNULER = "<:annuler:1495444256754761979>"

TYPE_DESCRIPTIONS = {
    "role": "Rôle donné à l'achat, gardé",
    "temp_role": "Rôle donné pendant une durée",
    "item": "Objet d'inventaire (utilisable ou collection)",
    "boost": "Multiplie le /eco daily pendant une durée",
}


# ============================================================
# 🧰 Outils
# ============================================================

def _guard(author_id: Optional[int]):
    async def check(interaction: Interaction) -> bool:
        if author_id is not None and interaction.user.id != author_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** de la commande peut utiliser ce __menu__."), ephemeral=True)
            return False
        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur** pour effectuer cette **action**."), ephemeral=True)
            return False
        return True
    return check


async def _show(interaction: Interaction, view) -> None:
    if interaction.response.is_done():
        await interaction.edit_original_response(view=view, allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.response.edit_message(view=view, allowed_mentions=discord.AllowedMentions.none())


async def _error(interaction: Interaction, message: str) -> None:
    await interaction.response.send_message(view=error_container(message), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class FormModal(discord.ui.Modal):
    """Fenêtre de saisie générique : fields = [(clé, TextInput), …]."""

    def __init__(self, title: str, fields: list[tuple[str, discord.ui.TextInput]],
                 on_submit: Callable[[Interaction, dict], Awaitable[None]]):
        super().__init__(title=title[:45])
        self._fields, self._on_submit_cb = fields, on_submit
        for _, field in fields:
            self.add_item(field)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_submit_cb(interaction, {key: field.value for key, field in self._fields})


def _info_fields(item_type: str, item: Optional[dict] = None) -> list[tuple[str, discord.ui.TextInput]]:
    item = item or {}
    fields = [
        ("name", discord.ui.TextInput(label="Nom", placeholder="Ex : Rôle Rouge, Pub dans #annonces",
                                      default=item.get("name"), max_length=50)),
        ("price", discord.ui.TextInput(label="Prix", placeholder="Ex : 1 500",
                                       default=str(item["price"]) if item.get("price") else None, max_length=16)),
        ("emoji", discord.ui.TextInput(label="Emoji (optionnel)", placeholder="Ex : 🎨 ou le nom d'un emoji du serveur",
                                       default=item.get("emoji"), required=False, max_length=64)),
        ("description", discord.ui.TextInput(label="Description (optionnelle)", style=discord.TextStyle.paragraph,
                                             default=item.get("description"), required=False, max_length=200)),
    ]
    if item_type in ("temp_role", "boost"):
        default = None
        if item.get("duration_seconds"):
            default = format_item_duration(item["duration_seconds"]).replace("j", "d").replace(" ", "")
        fields.append(("duration", discord.ui.TextInput(label="Durée", placeholder="Ex : 7d, 12h, 1d12h",
                                                        default=default, max_length=20)))
    return fields


def _parse_info(values: dict, guild: discord.Guild, bot) -> dict:
    """Valide la saisie des infos. Lève ShopError/EcoError."""
    data = {
        "name": normalize_name(values["name"]),
        "price": parse_int(values["price"], label="Prix", minimum=1, maximum=MAX_PRICE),
        "emoji": normalize_emoji(values.get("emoji"), guild_emojis=guild.emojis,
                                 get_emoji=getattr(bot, "get_emoji", None)),
        "description": normalize_description(values.get("description")),
    }
    if "duration" in values:
        data["duration_seconds"] = parse_item_duration(values["duration"])
    return data


# ============================================================
# 📋 Écran principal
# ============================================================

def _status(item: dict) -> str:
    if item_problem(item):
        return "⚠️"
    return "🟢" if item["enabled"] else "⚫"


async def create_articles_view(guild: discord.Guild, author_id: Optional[int], bot=None) -> BaseLayoutView:
    items = await list_items(guild.id)
    cfg = await load_eco_config(guild.id)
    limit = max_items(guild.id)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = Container()
    container.add_item(TextDisplay(
        f"# 🛒 Gestion de la boutique\n-# {len(items)} / {limit} articles · 🟢 visible · ⚫ masqué · ⚠️ incomplet"
    ))
    container.add_item(Separator())

    if items:
        container.add_item(TextDisplay("\n".join(
            f"{_status(i)} {item_title(i)} — {money(i['price'], cfg)} · {TYPE_LABELS[i['type']][0]}"
            for i in items
        )))
        edit = Select(placeholder="✏️ Modifier un article", options=[
            SelectOption(label=i["name"][:100], value=str(i["id"]), emoji=select_emoji(i.get("emoji")),
                         description=f"{TYPE_LABELS[i['type']][0]} · {'visible' if i['enabled'] else 'masqué'}")
            for i in items[:25]
        ])
        edit.callback = _cb_open_item(guild, author_id, bot)
        container.add_item(ActionRow(edit))
    else:
        container.add_item(TextDisplay("-# 🐦 Aucun article pour l'instant. Ajoute le premier ci-dessous !"))

    container.add_item(Separator())
    add = Select(
        placeholder="➕ Ajouter un article" if len(items) < limit else "Boutique pleine",
        disabled=len(items) >= limit,
        options=[SelectOption(label=label, value=key, emoji=emoji, description=TYPE_DESCRIPTIONS[key])
                 for key, (label, emoji) in TYPE_LABELS.items()],
    )
    add.callback = _cb_add_item(guild, author_id, bot)
    container.add_item(ActionRow(add))
    container.add_item(TextDisplay("-# Les membres achètent avec /eco shop · GuideOn Studio"))
    view.add_item(container)
    return view


def _cb_open_item(guild, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _show(interaction, await create_item_editor(guild, int(interaction.data["values"][0]), author_id, bot))
    return cb


def _cb_add_item(guild, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item_type = interaction.data["values"][0]

        async def on_submit(inter: Interaction, values: dict):
            try:
                data = _parse_info(values, guild, bot)
                item = await create_item(guild.id, type_=item_type, **data)
            except EcoError as exc:
                await _error(inter, str(exc))
                return
            await _show(inter, await create_item_editor(guild, item["id"], author_id, bot))
            await log_shop_change(guild, inter.user.id, f"**Article créé** : {item_title(item)} (masqué)")

        label = TYPE_LABELS[item_type][0]
        await interaction.response.send_modal(FormModal(f"Nouvel article · {label}", _info_fields(item_type), on_submit))
    return cb


# ============================================================
# ✏️ Éditeur d'un article
# ============================================================

async def create_item_editor(guild: discord.Guild, item_id: int, author_id: Optional[int], bot=None) -> BaseLayoutView:
    item = await get_item(guild.id, item_id)
    if item is None:
        return await create_articles_view(guild, author_id, bot)
    cfg = await load_eco_config(guild.id)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = Container()
    problem = item_problem(item)
    status = "🟢 **Visible** dans la boutique" if item["enabled"] else "⚫ **Masqué**"
    if problem:
        status = f"⚠️ **Incomplet** : {problem}"
    c.add_item(TextDisplay(f"# {item_title(item)}\n-# {TYPE_LABELS[item['type']][1]} {TYPE_LABELS[item['type']][0]} · {status}"))
    c.add_item(Separator())

    # Infos
    btn = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn.callback = _cb_edit_info(guild, item_id, author_id, bot)
    info = [f"**Prix** : {money(item['price'], cfg)}", f"**Effet** : {item_effect(item, guild)}"]
    if item.get("description"):
        info.append(f"-# {safe_text(item['description'])}")
    c.add_item(Section(TextDisplay("\n".join(info)), accessory=btn))
    c.add_item(Separator())

    # Réglage propre au type
    if item["type"] in ("role", "temp_role"):
        c.add_item(TextDisplay(f"**🎭 Rôle donné** : {role_text(guild, item.get('role_id'))}"))
        rs = RoleSelect(placeholder="Choisir le rôle donné par l'article", on_select=_cb_set_role(guild, item_id, author_id, bot))
        c.add_item(ActionRow(rs))
    elif item["type"] == "boost":
        c.add_item(TextDisplay(f"**🚀 Multiplicateur du daily** : x{item.get('multiplier') or '?'}"))
        ms = Select(placeholder="Choisir le multiplicateur", options=[
            SelectOption(label=f"x{m}", value=str(m), default=item.get("multiplier") == m) for m in MULTIPLIERS
        ])
        ms.callback = _cb_set_multiplier(guild, item_id, author_id, bot)
        c.add_item(ActionRow(ms))
    else:
        b = Button(label="Utilisable" if item["usable"] else "Collection",
                   style=ButtonStyle.success if item["usable"] else ButtonStyle.secondary)
        b.callback = _cb_toggle_usable(guild, item_id, author_id, bot)
        c.add_item(Section(TextDisplay(
            "**✨ Utilisation** :\n-# ➥ Utilisable : « Utiliser » dans /eco inventaire prévient le staff."
        ), accessory=b))
    c.add_item(Separator())

    # Stock / limite
    b_stock = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    b_stock.callback = _cb_edit_number(guild, item_id, author_id, bot, "stock")
    stock = "Illimité" if item["stock"] is None else f"{item['stock']} restant(s)"
    c.add_item(Section(TextDisplay(f"**📦 Stock** : {stock}"), accessory=b_stock))
    b_limit = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    b_limit.callback = _cb_edit_number(guild, item_id, author_id, bot, "per_member_limit")
    limit = "Aucune" if item["per_member_limit"] is None else f"{item['per_member_limit']} achat(s)"
    c.add_item(Section(TextDisplay(f"**👤 Limite par membre** : {limit}"), accessory=b_limit))
    c.add_item(Separator())

    # Rôle requis
    req = TextDisplay(f"**🔒 Rôle requis** : {role_text(guild, item.get('required_role_id')) if item.get('required_role_id') else 'Aucun'}")
    if item.get("required_role_id"):
        b_clear = Button(style=ButtonStyle.danger, emoji=EMOJI_SUPP)
        b_clear.callback = _cb_clear_required(guild, item_id, author_id, bot)
        c.add_item(Section(req, accessory=b_clear))
    else:
        c.add_item(req)
    rr = RoleSelect(placeholder="(Option) Réserver l'article à un rôle", on_select=_cb_set_required(guild, item_id, author_id, bot))
    c.add_item(ActionRow(rr))
    c.add_item(Separator())

    # Actions
    b_pub = Button(label="Masquer" if item["enabled"] else "Publier",
                   style=ButtonStyle.secondary if item["enabled"] else ButtonStyle.success,
                   emoji=EMOJI_ANNULER if item["enabled"] else EMOJI_VALIDER)
    b_pub.callback = _cb_toggle_enabled(guild, item_id, author_id, bot)
    b_del = Button(label="Supprimer", style=ButtonStyle.danger, emoji=EMOJI_SUPP)
    b_del.callback = _cb_delete(guild, item_id, author_id, bot)
    b_back = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
    b_back.callback = _cb_back(guild, author_id, bot)
    c.add_item(ActionRow(b_pub, b_del, b_back))
    view.add_item(c)
    return view


async def _apply(interaction: Interaction, guild, item_id, author_id, bot, change: str, **fields) -> None:
    """Enregistre une modification, réaffiche l'éditeur et journalise."""
    try:
        item = await update_item(guild.id, item_id, **fields)
    except EcoError as exc:
        await _error(interaction, str(exc))
        return
    await _show(interaction, await create_item_editor(guild, item_id, author_id, bot))
    await log_shop_change(guild, interaction.user.id, f"{item_title(item)} · {change}")


def _cb_edit_info(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await get_item(guild.id, item_id)
        if item is None:
            await _error(interaction, "Cet article **n'existe plus**.")
            return

        async def on_submit(inter: Interaction, values: dict):
            try:
                data = _parse_info(values, guild, bot)
            except EcoError as exc:
                await _error(inter, str(exc))
                return
            await _apply(inter, guild, item_id, author_id, bot, "infos modifiées", **data)

        await interaction.response.send_modal(FormModal("Modifier l'article", _info_fields(item["type"], item), on_submit))
    return cb


def _cb_set_role(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction, role_ids: list[int]):
        if not await check(interaction):
            return
        role = guild.get_role(role_ids[0])
        problem = shop_role_problem(guild, role)
        if problem:
            await _error(interaction, problem)
            return
        await _apply(interaction, guild, item_id, author_id, bot, f"rôle donné : {role.mention}", role_id=role.id)
    return cb


def _cb_set_multiplier(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        m = int(interaction.data["values"][0])
        await _apply(interaction, guild, item_id, author_id, bot, f"multiplicateur x{m}", multiplier=m)
    return cb


def _cb_toggle_usable(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await get_item(guild.id, item_id)
        if item is None:
            await _error(interaction, "Cet article **n'existe plus**.")
            return
        usable = not item["usable"]
        await _apply(interaction, guild, item_id, author_id, bot,
                     "objet utilisable" if usable else "objet de collection", usable=usable)
    return cb


_NUMBER_FIELDS = {
    "stock": ("📦 Stock", "Exemplaires restants (vide = illimité)", 0, MAX_STOCK, "stock"),
    "per_member_limit": ("👤 Limite par membre", "Achats max par membre (vide = aucune)", 1, MAX_PER_MEMBER, "limite par membre"),
}


def _cb_edit_number(guild, item_id, author_id, bot, key: str):
    check = _guard(author_id)
    title, label, minimum, maximum, change = _NUMBER_FIELDS[key]

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await get_item(guild.id, item_id)
        if item is None:
            await _error(interaction, "Cet article **n'existe plus**.")
            return

        async def on_submit(inter: Interaction, values: dict):
            try:
                n = parse_int(values["value"], label=title.split(" ", 1)[1], minimum=minimum, maximum=maximum, allow_empty=True)
            except EcoError as exc:
                await _error(inter, str(exc))
                return
            shown = "illimité" if n is None and key == "stock" else ("aucune" if n is None else n)
            await _apply(inter, guild, item_id, author_id, bot, f"{change} : {shown}", **{key: n})

        current = item.get(key)
        field = discord.ui.TextInput(label=label[:45], placeholder="Vide = pas de limite",
                                     default=str(current) if current is not None else None, required=False, max_length=10)
        await interaction.response.send_modal(FormModal(title, [("value", field)], on_submit))
    return cb


def _cb_set_required(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction, role_ids: list[int]):
        if not await check(interaction):
            return
        role = guild.get_role(role_ids[0])
        if role is None or role.is_default():
            await _error(interaction, "Choisis un **rôle** (pas @everyone).")
            return
        await _apply(interaction, guild, item_id, author_id, bot, f"réservé à {role.mention}", required_role_id=role.id)
    return cb


def _cb_clear_required(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _apply(interaction, guild, item_id, author_id, bot, "plus de rôle requis", required_role_id=None)
    return cb


def _cb_toggle_enabled(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await get_item(guild.id, item_id)
        if item is None:
            await _error(interaction, "Cet article **n'existe plus**.")
            return
        enabled = not item["enabled"]
        if enabled and item["type"] in ("role", "temp_role"):
            problem = shop_role_problem(guild, guild.get_role(item["role_id"]) if item.get("role_id") else None)
            if problem and item.get("role_id"):
                await _error(interaction, problem)
                return
        await _apply(interaction, guild, item_id, author_id, bot, "publié" if enabled else "masqué", enabled=enabled)
    return cb


def _cb_delete(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await get_item(guild.id, item_id)
        if item is None:
            await _show(interaction, await create_articles_view(guild, author_id, bot))
            return
        view = BaseLayoutView(owner_id=author_id, timeout=120)
        c = Container()
        c.add_item(TextDisplay(
            f"### {EMOJI_SUPP} Supprimer {item_title(item)} ?\n"
            "-# Les exemplaires déjà achetés restent dans les inventaires, "
            "et les rôles temporaires vendus se termineront normalement."
        ))
        ok = Button(label="Supprimer", style=ButtonStyle.danger, emoji=EMOJI_SUPP)
        no = Button(label="Annuler", style=ButtonStyle.secondary, emoji=EMOJI_BACK)

        async def on_ok(inter: Interaction):
            if not await check(inter):
                return
            deleted = await delete_item(guild.id, item_id)
            await _show(inter, await create_articles_view(guild, author_id, bot))
            if deleted:
                await log_shop_change(guild, inter.user.id, f"**Article supprimé** : {item_title(deleted)}")

        async def on_no(inter: Interaction):
            if not await check(inter):
                return
            await _show(inter, await create_item_editor(guild, item_id, author_id, bot))

        ok.callback, no.callback = on_ok, on_no
        c.add_item(ActionRow(ok, no))
        view.add_item(c)
        await _show(interaction, view)
    return cb


def _cb_back(guild, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _show(interaction, await create_articles_view(guild, author_id, bot))
    return cb

