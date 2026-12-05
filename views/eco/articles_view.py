"""
views/eco/articles_view.py — Gestion des articles de la boutique (admin).

Accueil (2026-12-05) :
    Titre / ─ / « Liste des articles » + bouton / « Ajouter un article » +
    bouton / ─ / Documentation / ─ / GuideOn Studio.

  - Liste : page paginée (ARTICLES_PER_PAGE par page), un article par ligne
    avec un bouton « détail » (emoji lister) qui ouvre son éditeur.
  - Ajouter : page de choix du type, puis la fenêtre de création habituelle.
  - Depuis l'éditeur, « Retour » revient à la page de la liste où se trouve
    l'article.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Awaitable, Callable, Optional

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, Section, Select, Separator, TextDisplay

from utils.container_universel import error_container
from utils.perm_admin import is_admin
from utils.settings import settings
from utils.managers.eco_log_manager import log_shop_change
from utils.managers.eco_manager import EcoError, load_eco_config, money
from utils.managers.eco_shop_manager import (
    MAX_PER_MEMBER,
    MAX_PRICE,
    MAX_STOCK,
    BOOST_TARGETS,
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
    shop_role_problem,
    update_item,
)

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import boost_label, item_effect, item_title, role_text, safe_text
from views.eco.eco_style import eco_container

log = logging.getLogger(__name__)


# ============================================================
# 😂 Emojis
# ============================================================

EMOJI_EDIT = "<:modifier:1495444144712192003>"
EMOJI_SUPP = "<:supprimer:1495444051623809075>"
EMOJI_BACK = "<:retour:1515658955190308995>"
EMOJI_VALIDER = "<:valider:1495444292867723284>"
EMOJI_ANNULER = "<:annuler:1495444256754761979>"
EMOJI_SHOP = "<:magasin:1558435175862509681>"
EMOJI_LISTER = "<:lister:1495445288364675192>"
EMOJI_PREV = "<:precedent:1515658763913138236>"
EMOJI_NEXT = "<:suivant:1515658825913339904>"
EMOJI_AJOUTER = "<:plus:1495444111505752154>"


# ============================================================
# ⚙️ Paramètres
# ============================================================

TYPE_DESCRIPTIONS = {
    "role": "Rôle donné à l'achat, gardé",
    "temp_role": "Rôle donné pendant une durée",
    "item": "Objet d'inventaire (utilisable ou collection)",
    "boost": "Boost du daily ou de l'EXP pendant une durée",
}

NO_PING = discord.AllowedMentions.none()
ARTICLES_PER_PAGE = 8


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


_CURRENT: "OrderedDict[int, discord.ui.View]" = OrderedDict()
_CURRENT_MAX = 500


async def _show(interaction: Interaction, view) -> None:
    message = getattr(interaction, "message", None)
    if message is not None and getattr(message, "id", None) is not None:
        previous = _CURRENT.pop(message.id, None)
        if previous is not None and previous is not view:
            previous.stop()
        if isinstance(view, discord.ui.View):
            _CURRENT[message.id] = view
            while len(_CURRENT) > _CURRENT_MAX:
                _CURRENT.popitem(last=False)
    if interaction.response.is_done():
        await interaction.edit_original_response(view=view, allowed_mentions=NO_PING)
    else:
        await interaction.response.edit_message(view=view, allowed_mentions=NO_PING)


def remember_view(message, view) -> None:
    if message is not None and getattr(message, "id", None) is not None:
        _CURRENT[message.id] = view


async def _error(interaction: Interaction, message: str) -> None:
    await interaction.response.send_message(view=error_container(message), ephemeral=True, allowed_mentions=NO_PING)


# ============================================================
# 🪟 Fenêtres de saisie (modals avec menus intégrés)
# ============================================================

class FormModal(discord.ui.Modal):
    """Fenêtre de saisie."""

    def __init__(self, title: str, fields: list[tuple[str, discord.ui.Label]],
                 on_submit: Callable[[Interaction, dict], Awaitable[None]]):
        super().__init__(title=title[:45])
        self._fields, self._on_submit_cb = fields, on_submit
        for _, field in fields:
            self.add_item(field)

    @staticmethod
    def _value(label: discord.ui.Label):
        comp = label.component
        if isinstance(comp, discord.ui.TextInput):
            return comp.value
        if isinstance(comp, discord.ui.RoleSelect):
            return [r.id for r in comp.values]
        return list(comp.values)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_submit_cb(interaction, {key: self._value(field) for key, field in self._fields})


def _text(label: str, *, description: Optional[str] = None, default=None, placeholder: Optional[str] = None,
          required: bool = True, max_length: int = 100, paragraph: bool = False) -> discord.ui.Label:
    return discord.ui.Label(text=label[:45], description=description, component=discord.ui.TextInput(
        style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short,
        default=default, placeholder=placeholder, required=required, max_length=max_length,
    ))


def _role_field(label: str, *, description: str, current: Optional[int], required: bool) -> discord.ui.Label:
    defaults = [discord.SelectDefaultValue(id=current, type=discord.SelectDefaultValueType.role)] if current else []
    return discord.ui.Label(text=label[:45], description=description[:100], component=discord.ui.RoleSelect(
        placeholder="Choisir un rôle", min_values=1 if required else 0, max_values=1,
        required=required, default_values=defaults,
    ))


def _target_field(current: Optional[str]) -> discord.ui.Label:
    return discord.ui.Label(text="Ce que booste l'article", component=discord.ui.Select(
        min_values=1, max_values=1, required=True,
        options=[SelectOption(label=f"Boost {label}", value=key, emoji=emoji, description=desc[:100],
                              default=key == (current or "daily"))
                 for key, (label, emoji, desc) in BOOST_TARGETS.items()],
    ))


def _duration_default(item: dict) -> Optional[str]:
    if not item.get("duration_seconds"):
        return None
    return format_item_duration(item["duration_seconds"]).replace("j", "d").replace(" ", "")


def _info_fields(item_type: str, item: Optional[dict] = None, *, creating: bool = False) -> list[tuple[str, discord.ui.Label]]:
    """Champs de la fenêtre « infos »."""

    item = item or {}
    fields: list[tuple[str, discord.ui.Label]] = [
        ("name", _text("Nom", default=item.get("name"), placeholder="Ex : Rôle spécial, Pub dans #annonces", max_length=50)),
        ("price", _text("Prix", default=str(item["price"]) if item.get("price") else None, placeholder="Ex : 1 500", max_length=16)),
    ]
    if creating and item_type in ("role", "temp_role"):
        fields.append(("role", _role_field("Rôle donné à l'achat", required=True, current=None, description="Pas de rôle avec permissions sensible.")))

    if creating and item_type == "boost":
        fields.append(("target", _target_field(None)))

    if item_type in ("temp_role", "boost"):
        fields.append(("duration", _text("Durée", default=_duration_default(item), placeholder="Ex : 7d, 12h, 1d12h", max_length=20)))

    if len(fields) < 4 or not creating:
        fields.append(("emoji", _text("Emoji (optionnel)", default=item.get("emoji"), required=False, max_length=64, placeholder="Ex : 🎨 ou emoji custom")))

    fields.append(("description", _text("Description (optionnelle)", default=item.get("description"), required=False, max_length=200, paragraph=True)))
    return fields[:5]


def _parse_info(values: dict, guild: discord.Guild, bot) -> dict:
    """Valide la saisie des infos."""

    data = {
        "name": normalize_name(values["name"]),
        "price": parse_int(values["price"], label="Prix", minimum=1, maximum=MAX_PRICE),
        "description": normalize_description(values.get("description")),
    }
    if "emoji" in values:
        data["emoji"] = normalize_emoji(values.get("emoji"), guild_emojis=guild.emojis,
                                        get_emoji=getattr(bot, "get_emoji", None))
    if "duration" in values:
        data["duration_seconds"] = parse_item_duration(values["duration"])
    if values.get("target"):
        data["boost_target"] = values["target"][0]
    return data


# ============================================================
# 📋 Écran principal
# ============================================================

def _status(item: dict) -> str:
    if item_problem(item):
        return "⚠️"
    return "🟢" if item["enabled"] else "⚫"


def _type_text(item: dict) -> str:
    if item["type"] == "boost":
        return boost_label(item.get("boost_target"))
    return TYPE_LABELS[item["type"]][0]


async def create_articles_view(guild: discord.Guild, author_id: Optional[int], bot=None) -> BaseLayoutView:
    """Accueil de /eco articles."""
    items = await list_items(guild.id)
    limit = max_items(guild.id)
    full = len(items) >= limit

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = eco_container()
    container.add_item(TextDisplay(f"# {EMOJI_SHOP} Gestion de la boutique"))
    container.add_item(Separator())

    visible = sum(1 for i in items if i["enabled"] and not item_problem(i))
    btn_list = Button(label="Voir", style=ButtonStyle.secondary, emoji=EMOJI_LISTER, disabled=not items)
    btn_list.callback = _cb_open_list(guild, author_id, bot, page=0)
    container.add_item(Section(
        TextDisplay(
            "**📋 Liste des articles**\n"
            + (f"-# ➥ {len(items)} article{'s' if len(items) > 1 else ''} · {visible} visible{'s' if visible > 1 else ''} en boutique."
               if items else "-# ➥ Aucun article pour l'instant.")
        ),
        accessory=btn_list,
    ))

    btn_add = Button(label="Boutique pleine" if full else "Ajouter", style=ButtonStyle.success,
                     emoji="<:plus:1495444111505752154>", disabled=full)
    btn_add.callback = _cb_open_new_item(guild, author_id, bot)
    container.add_item(Section(
        TextDisplay(
            "**➕ Ajouter un article**\n"
            + (f"-# ➥ {items_full_hint(guild.id)}" if full else "-# ➥ Rôle, rôle temporaire, objet ou boost.")
        ),
        accessory=btn_add,
    ))
    container.add_item(Separator())

    container.add_item(ActionRow(Button(label="Documentation", style=ButtonStyle.link, url=settings.doc_url, emoji="📚")))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))
    view.add_item(container)
    return view


def items_full_hint(guild_id: int) -> str:
    from utils.managers.eco_shop_manager import MAX_ITEMS_GOLD
    limit = max_items(guild_id)
    if limit >= MAX_ITEMS_GOLD:
        return f"La boutique est pleine ({limit} articles maximum)."
    return f"La boutique est pleine ({limit} articles). Passe en **Gold+** pour aller jusqu'à {MAX_ITEMS_GOLD}."


async def create_list_view(guild: discord.Guild, author_id: Optional[int], bot=None, *, page: int = 0) -> BaseLayoutView:
    """Liste paginée des articles, un bouton « détail » par article."""
    items = await list_items(guild.id)
    cfg = await load_eco_config(guild.id)
    pages = max(1, -(-len(items) // ARTICLES_PER_PAGE))
    page = max(0, min(page, pages - 1))

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = eco_container()
    c.add_item(TextDisplay(
        f"# 📋 Liste des articles\n-# {len(items)} article{'s' if len(items) > 1 else ''} · "
        "🟢 visible · ⚫ masqué · ⚠️ incomplet"
    ))
    c.add_item(Separator())

    chunk = items[page * ARTICLES_PER_PAGE:(page + 1) * ARTICLES_PER_PAGE]
    if chunk:
        for item in chunk:
            btn = Button(style=ButtonStyle.secondary, emoji=EMOJI_LISTER)
            btn.callback = _cb_open_item_id(guild, item["id"], author_id, bot)
            c.add_item(Section(
                TextDisplay(f"{_status(item)} {item_title(item)}\n-# {money(item['price'], cfg)} · {_type_text(item)}"),
                accessory=btn,
            ))
    else:
        c.add_item(TextDisplay("-# 🐦 Aucun article pour l'instant."))
    c.add_item(Separator())

    prev = Button(style=ButtonStyle.secondary, emoji=EMOJI_PREV, disabled=page <= 0)
    prev.callback = _cb_open_list(guild, author_id, bot, page=page - 1)
    nxt = Button(style=ButtonStyle.secondary, emoji=EMOJI_NEXT, disabled=page >= pages - 1)
    nxt.callback = _cb_open_list(guild, author_id, bot, page=page + 1)
    back = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
    back.callback = _cb_back(guild, author_id, bot)
    c.add_item(ActionRow(prev, nxt, back))
    c.add_item(TextDisplay(f"-# Page {page + 1}/{pages} · GuideOn Studio"))
    view.add_item(c)
    return view


async def create_new_item_view(guild: discord.Guild, author_id: Optional[int], bot=None) -> BaseLayoutView:
    """Création : choix du type, puis la fenêtre de création."""
    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = eco_container()
    c.add_item(TextDisplay(f"# {EMOJI_AJOUTER} Ajouter un article\n-# Choisis le type, puis remplis la fenêtre."))
    c.add_item(Separator())
    c.add_item(TextDisplay("\n".join(
        f"{emoji} **{label}**\n-# ➥ {TYPE_DESCRIPTIONS[key]}." for key, (label, emoji) in TYPE_LABELS.items()
    )))
    c.add_item(Separator())
    add = Select(
        placeholder="➕ Choisir le type d'article",
        options=[SelectOption(label=label, value=key, emoji=emoji, description=TYPE_DESCRIPTIONS[key])
                 for key, (label, emoji) in TYPE_LABELS.items()],
    )
    add.callback = _cb_add_item(guild, author_id, bot)
    c.add_item(ActionRow(add))
    back = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
    back.callback = _cb_back(guild, author_id, bot)
    c.add_item(ActionRow(back))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# L'article est créé masqué : publie-le une fois complet · GuideOn Studio"))
    view.add_item(c)
    return view


async def _page_of(guild_id: int, item_id: int) -> int:
    ids = [i["id"] for i in await list_items(guild_id)]
    return ids.index(item_id) // ARTICLES_PER_PAGE if item_id in ids else 0


def _cb_open_list(guild, author_id, bot, *, page: int):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _show(interaction, await create_list_view(guild, author_id, bot, page=page))
    return cb


def _cb_open_item_id(guild, item_id: int, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _show(interaction, await create_item_editor(guild, item_id, author_id, bot))
    return cb


def _cb_open_new_item(guild, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        if len(await list_items(guild.id)) >= max_items(guild.id):
            await _error(interaction, items_full_hint(guild.id))
            return
        await _show(interaction, await create_new_item_view(guild, author_id, bot))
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
            except EcoError as exc:
                await _error(inter, str(exc))
                return
            role_warning = None
            if values.get("role"):
                role = guild.get_role(values["role"][0])
                role_warning = shop_role_problem(guild, role)
                if role_warning is None:
                    data["role_id"] = role.id
            try:
                item = await create_item(guild.id, type_=item_type, **data)
            except EcoError as exc:
                await _error(inter, str(exc))
                return
            await _show(inter, await create_item_editor(guild, item["id"], author_id, bot))
            if role_warning:
                await inter.followup.send(view=error_container(
                    f"Article créé, mais **sans rôle** : {role_warning}\n-# ➥ Choisis un autre rôle avec le bouton « Rôles »."
                ), ephemeral=True, allowed_mentions=NO_PING)
            await log_shop_change(guild, inter.user.id, f"**Article créé** : {item_title(item)} (masqué)")

        label = TYPE_LABELS[item_type][0]
        await interaction.response.send_modal(
            FormModal(f"Nouvel article · {label}", _info_fields(item_type, creating=True), on_submit)
        )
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
    c = eco_container()
    problem = item_problem(item)
    status = "🟢 **Visible** dans la boutique" if item["enabled"] else "⚫ **Masqué**"
    if problem:
        status = f"⚠️ **Incomplet** : {problem}"
    c.add_item(TextDisplay(f"# {item_title(item)}\n-# {TYPE_LABELS[item['type']][1]} {_type_text(item)} · {status}"))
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
    if item["type"] == "boost":
        c.add_item(TextDisplay(
            f"**🚀 Boost** : {boost_label(item.get('boost_target'))} **x{item.get('multiplier') or '?'}**\n"
            f"-# ➥ Multiplie le {BOOST_TARGETS.get(item.get('boost_target'), ('', '', '?'))[2]}."
        ))
        ts = Select(placeholder="Ce que booste l'article", options=[
            SelectOption(label=f"Boost {label}", value=key, emoji=emoji, description=desc[:100],
                         default=item.get("boost_target") == key)
            for key, (label, emoji, desc) in BOOST_TARGETS.items()
        ])
        ts.callback = _cb_set_target(guild, item_id, author_id, bot)
        ms = Select(placeholder="Choisir le multiplicateur", options=[
            SelectOption(label=f"x{m}", value=str(m), default=item.get("multiplier") == m) for m in MULTIPLIERS
        ])
        ms.callback = _cb_set_multiplier(guild, item_id, author_id, bot)
        c.add_item(ActionRow(ts))
        c.add_item(ActionRow(ms))
        c.add_item(Separator())
    elif item["type"] == "item":
        b = Button(label="Utilisable" if item["usable"] else "Collection",
                   style=ButtonStyle.success if item["usable"] else ButtonStyle.secondary)
        b.callback = _cb_toggle_usable(guild, item_id, author_id, bot)
        c.add_item(Section(TextDisplay(
            "**✨ Utilisation** :\n-# ➥ Utilisable : « Utiliser » dans /eco inventaire prévient le staff."
        ), accessory=b))
        c.add_item(Separator())

    # Rôles (fenêtre dédiée)
    lines = []
    if item["type"] in ("role", "temp_role"):
        lines.append(f"**🎭 Rôle donné** : {role_text(guild, item.get('role_id'))}")
    required = role_text(guild, item.get("required_role_id")) if item.get("required_role_id") else "Aucun (tout le monde)"
    lines.append(f"**🔒 Rôle requis** : {required}")
    b_roles = Button(label="Rôles", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    b_roles.callback = _cb_edit_roles(guild, item_id, author_id, bot)
    c.add_item(Section(TextDisplay("\n".join(lines)), accessory=b_roles))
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

    # Actions
    b_pub = Button(label="Masquer" if item["enabled"] else "Publier",
                   style=ButtonStyle.secondary if item["enabled"] else ButtonStyle.success,
                   emoji=EMOJI_ANNULER if item["enabled"] else EMOJI_VALIDER)
    b_pub.callback = _cb_toggle_enabled(guild, item_id, author_id, bot)
    b_del = Button(label="Supprimer", style=ButtonStyle.danger, emoji=EMOJI_SUPP)
    b_del.callback = _cb_delete(guild, item_id, author_id, bot)
    b_back = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
    b_back.callback = _cb_open_list(guild, author_id, bot, page=await _page_of(guild.id, item_id))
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


async def _get_or_error(interaction: Interaction, guild, item_id) -> Optional[dict]:
    item = await get_item(guild.id, item_id)
    if item is None:
        await _error(interaction, "Cet article **n'existe plus**.")
    return item


def _cb_edit_info(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await _get_or_error(interaction, guild, item_id)
        if item is None:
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


def _cb_edit_roles(guild, item_id, author_id, bot):
    """Fenêtre « Rôles » : rôle donné (si l'article en donne un) + rôle requis."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await _get_or_error(interaction, guild, item_id)
        if item is None:
            return
        gives_role = item["type"] in ("role", "temp_role")
        fields = []
        if gives_role:
            fields.append(("role", _role_field("Rôle donné à l'achat", required=True, current=item.get("role_id"),
                                               description="Pas de rôle de modération/admin, ni au-dessus du bot.")))
        fields.append(("required", _role_field("Rôle requis pour acheter (optionnel)", required=False,
                                               current=item.get("required_role_id"),
                                               description="Vide = tout le monde peut acheter.")))

        async def on_submit(inter: Interaction, values: dict):
            current = await _get_or_error(inter, guild, item_id)  # état actuel, pas celui à l'ouverture
            if current is None:
                return
            changes, texts = {}, []
            if gives_role:
                role = guild.get_role(values["role"][0]) if values.get("role") else None
                problem = shop_role_problem(guild, role)
                if problem:
                    await _error(inter, problem)
                    return
                if role.id != current.get("role_id"):
                    changes["role_id"] = role.id
                    texts.append(f"rôle donné : {role.mention}")
            req_ids = values.get("required") or []
            req = guild.get_role(req_ids[0]) if req_ids else None
            if req_ids and (req is None or req.is_default()):
                await _error(inter, "Rôle requis : choisis un **rôle** (pas @everyone).")
                return
            new_required = req.id if req else None
            if new_required != current.get("required_role_id"):
                changes["required_role_id"] = new_required
                texts.append(f"réservé à {req.mention}" if req else "plus de rôle requis")
            if not changes:
                await _show(inter, await create_item_editor(guild, item_id, author_id, bot))
                return
            await _apply(inter, guild, item_id, author_id, bot, " · ".join(texts), **changes)

        await interaction.response.send_modal(FormModal("Rôles de l'article", fields, on_submit))
    return cb


def _cb_set_target(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        target = interaction.data["values"][0]
        await _apply(interaction, guild, item_id, author_id, bot, f"cible : {boost_label(target)}", boost_target=target)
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
        item = await _get_or_error(interaction, guild, item_id)
        if item is None:
            return
        usable = not item["usable"]
        await _apply(interaction, guild, item_id, author_id, bot,
                     "objet utilisable" if usable else "objet de collection", usable=usable)
    return cb


_NUMBER_FIELDS = {
    "stock": ("📦 Stock", "Exemplaires restants", "Vide = illimité", 0, MAX_STOCK, "stock"),
    "per_member_limit": ("👤 Limite par membre", "Achats max par membre", "Vide = aucune limite", 1, MAX_PER_MEMBER, "limite par membre"),
}


def _cb_edit_number(guild, item_id, author_id, bot, key: str):
    check = _guard(author_id)
    title, label, hint, minimum, maximum, change = _NUMBER_FIELDS[key]

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await _get_or_error(interaction, guild, item_id)
        if item is None:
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
        field = _text(label, description=hint, default=str(current) if current is not None else None,
                      required=False, max_length=10, placeholder=hint)
        await interaction.response.send_modal(FormModal(title, [("value", field)], on_submit))
    return cb


def _cb_toggle_enabled(guild, item_id, author_id, bot):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        item = await _get_or_error(interaction, guild, item_id)
        if item is None:
            return
        enabled = not item["enabled"]
        if enabled and item["type"] in ("role", "temp_role") and item.get("role_id"):
            problem = shop_role_problem(guild, guild.get_role(item["role_id"]))
            if problem:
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
        c = eco_container()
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
            page = await _page_of(guild.id, item_id)
            deleted = await delete_item(guild.id, item_id)
            remaining = await list_items(guild.id)
            await _show(inter, await create_list_view(guild, author_id, bot, page=page) if remaining
                        else await create_articles_view(guild, author_id, bot))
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