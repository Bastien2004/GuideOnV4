"""
views/eco/config_shop_view.py — Personnalisation du catalogue /eco shop (/eco config_shop).

Séparé de /eco articles (qui gère les ARTICLES) : ici on ne règle que
l'habillage du catalogue.

  - Titre et description : vides = texte GuideOn.
  - Couleur de la barre latérale (toutes les pages de la boutique).
  - Image (Gold+) : affichée sous le titre. Gardée si le serveur perd Gold+,
    mais plus affichée (comme l'image de bienvenue).
  - Aperçu : la boutique telle que la verront les membres (privé).
  - Tout réinitialiser : confirmation dans l'interface.

Chaque modification est journalisée dans les logs économie.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Section, Separator, TextDisplay

from utils.boutique.gold_manager import is_gold, send_gold_error
from utils.bienvenue_render import is_valid_image_url
from utils.container_universel import error_container
from utils.managers.eco_log_manager import log_shop_change
from utils.managers.eco_manager import load_eco_config, save_eco_config
from utils.perm_admin import is_admin

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import safe_text
from views.eco.shop_view import DEFAULT_SHOP_TITLE, build_shop_view
from views.eco.eco_style import ECO_COLOR, eco_container

log = logging.getLogger(__name__)

EMOJI_EDIT = "<:modifier:1495444144712192003>"
EMOJI_SUPP = "<:supprimer:1495444051623809075>"
TITLE_MAX = 100
DESCRIPTION_MAX = 1000
DESCRIPTION_PREVIEW = 180
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")

# Quelques couleurs proposées dans la fenêtre (exemples).
COLOR_EXAMPLES = "#5865F2 (bleu Discord), #57F287 (vert), #FEE75C (jaune), #ED4245 (rouge), #EB459E (rose)"


def parse_color(raw: str) -> Optional[int]:
    """'#5865F2' ou '5865f2' → entier ; vide → None (couleur par défaut). Lève ValueError sinon."""
    raw = (raw or "").strip()
    if not raw:
        return None
    m = _HEX.match(raw)
    if not m:
        raise ValueError("La couleur doit être un code hexadécimal à 6 caractères, ex : `#5865F2`.")
    return int(m.group(1), 16)


def color_label(value: Optional[int]) -> str:
    return f"`#{value:06X}`" if value is not None else "`Par défaut (#57F287)`"


# ============================================================
# 🧩 Interface
# ============================================================

async def create_config_shop_view(guild: discord.Guild, author_id: Optional[int]) -> BaseLayoutView:
    cfg = await load_eco_config(guild.id)
    gold = is_gold(guild.id)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    color = cfg.get("shop_color")
    c = eco_container(accent_colour=discord.Colour(color) if color is not None else ECO_COLOR)
    c.add_item(TextDisplay("# 🎨 Personnalisation de la boutique"))
    c.add_item(TextDisplay("-# Habillage du /eco shop. Les articles se gèrent avec /eco articles."))
    c.add_item(Separator())

    title = cfg.get("shop_title")
    btn_title = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_title.callback = _cb_edit_text(guild.id, author_id, key="shop_title")
    c.add_item(Section(
        TextDisplay(f"**🏷️ Titre** :\n-# ➥ {safe_text(title) if title else f'{DEFAULT_SHOP_TITLE} *(par défaut)*'}"),
        accessory=btn_title,
    ))

    desc = (cfg.get("shop_description") or "").strip()
    preview = safe_text(desc[:DESCRIPTION_PREVIEW] + ("…" if len(desc) > DESCRIPTION_PREVIEW else "")) if desc else None
    btn_desc = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_desc.callback = _cb_edit_text(guild.id, author_id, key="shop_description")
    c.add_item(Section(
        TextDisplay(f"**📝 Description** :\n-# ➥ {preview or 'Texte GuideOn *(par défaut)*'}"),
        accessory=btn_desc,
    ))

    btn_color = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_color.callback = _cb_edit_color(guild.id, author_id)
    c.add_item(Section(
        TextDisplay(f"**🎨 Couleur de la barre** :\n-# ➥ {color_label(color)}"),
        accessory=btn_color,
    ))
    c.add_item(Separator())

    image = cfg.get("shop_image_url")
    if not gold:
        btn_img = Button(label="Gold+", style=ButtonStyle.blurple, emoji="✨")
        btn_img.callback = _cb_gold_lock(author_id)
        img_txt = "-# ➥ Réservée aux serveurs **Gold+**." + (" *(image enregistrée, non affichée)*" if image else "")
    elif image:
        btn_img = Button(label="Retirer", style=ButtonStyle.danger, emoji=EMOJI_SUPP)
        btn_img.callback = _cb_clear_image(guild.id, author_id)
        img_txt = f"-# ➥ [Voir l'image]({image})"
    else:
        btn_img = Button(label="Ajouter", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
        btn_img.callback = _cb_edit_image(guild.id, author_id)
        img_txt = "-# ➥ Aucune. Lien https vers une image (Discord, Imgur, .png, .jpg, .gif, .webp)."
    c.add_item(Section(TextDisplay(f"**🖼️ Image** ✨ :\n{img_txt}"), accessory=btn_img))
    c.add_item(Separator())

    btn_preview = Button(label="Aperçu", style=ButtonStyle.primary, emoji="👁️")
    btn_preview.callback = _cb_preview(guild.id, author_id)
    btn_reset = Button(label="Tout réinitialiser", style=ButtonStyle.danger, emoji="<:recharger:1495444327629852703>")
    btn_reset.callback = _cb_reset_ask(guild.id, author_id)
    c.add_item(ActionRow(btn_preview, btn_reset))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# GuideOn Studio"))
    view.add_item(c)
    return view


def create_reset_confirm_view(guild_id: int, author_id: Optional[int]) -> BaseLayoutView:
    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = eco_container()
    c.add_item(TextDisplay("# ⚠️ Réinitialiser la personnalisation"))
    c.add_item(Separator())
    c.add_item(TextDisplay("Titre, description, couleur et image reviennent à l'affichage **GuideOn**.\n-# Les articles ne sont pas touchés."))
    ok = Button(label="Réinitialiser", style=ButtonStyle.danger, emoji="<:recharger:1495444327629852703>")
    ok.callback = _cb_reset_confirm(guild_id, author_id)
    no = Button(label="Annuler", style=ButtonStyle.secondary)
    no.callback = _cb_back(guild_id, author_id)
    c.add_item(ActionRow(ok, no))
    view.add_item(c)
    return view


# ============================================================
# 📑 Callbacks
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


async def _rerender(interaction: Interaction, guild_id: int, author_id) -> None:
    view = await create_config_shop_view(interaction.guild, author_id)
    if interaction.response.is_done():
        await interaction.edit_original_response(view=view)
    else:
        await interaction.response.edit_message(view=view)


async def _log(interaction: Interaction, change: str) -> None:
    try:
        await log_shop_change(interaction.guild, interaction.user.id, f"**Personnalisation** · {change}")
    except Exception:
        log.exception("[ECO_CONFIG_SHOP] Log impossible (guild=%s)", interaction.guild_id)


class _TextModal(discord.ui.Modal):
    def __init__(self, *, title: str, label: str, default: Optional[str], max_length: int, paragraph: bool, on_done):
        super().__init__(title=title)
        self._on_done = on_done
        self.value_input = discord.ui.TextInput(
            label=label, default=default or None, required=False, max_length=max_length,
            style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short,
            placeholder="Laisser vide pour revenir au texte GuideOn" if not paragraph else
            "Texte affiché en haut de la boutique (mise en forme Discord acceptée). Vide = texte GuideOn.",
        )
        self.add_item(self.value_input)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_done(interaction, self.value_input.value)


def _cb_edit_text(guild_id: int, author_id, *, key: str):
    check = _guard(author_id)
    is_title = key == "shop_title"

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        cfg = await load_eco_config(guild_id)

        async def on_done(inter: Interaction, raw: str):
            if not await check(inter):
                return
            value = (raw or "").strip()
            if is_title:
                value = " ".join(value.split())
            await save_eco_config(guild_id, {key: value or None})
            await _rerender(inter, guild_id, author_id)
            label = "Titre" if is_title else "Description"
            await _log(inter, f"**{label}** : {'personnalisé' if value else 'texte GuideOn'}"
                       + (f" ➜ {safe_text(value)}" if is_title and value else ""))

        await interaction.response.send_modal(_TextModal(
            title="🏷️ Titre de la boutique" if is_title else "📝 Description de la boutique",
            label="Titre" if is_title else "Description",
            default=cfg.get(key), max_length=TITLE_MAX if is_title else DESCRIPTION_MAX,
            paragraph=not is_title, on_done=on_done,
        ))
    return cb


class _ColorModal(discord.ui.Modal):
    def __init__(self, *, default: Optional[int], on_done):
        super().__init__(title="🎨 Couleur de la boutique")
        self._on_done = on_done
        self.value_input = discord.ui.TextInput(
            label="Code couleur (vide = par défaut)", required=False, max_length=7,
            default=f"#{default:06X}" if default is not None else None,
            placeholder="#5865F2",
        )
        self.add_item(discord.ui.TextDisplay(f"-# Exemples : {COLOR_EXAMPLES}"))
        self.add_item(self.value_input)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_done(interaction, self.value_input.value)


def _cb_edit_color(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        cfg = await load_eco_config(guild_id)

        async def on_done(inter: Interaction, raw: str):
            if not await check(inter):
                return
            try:
                value = parse_color(raw)
            except ValueError as exc:
                await inter.response.send_message(view=error_container(str(exc)), ephemeral=True)
                return
            await save_eco_config(guild_id, {"shop_color": value})
            await _rerender(inter, guild_id, author_id)
            await _log(inter, f"**Couleur** : {color_label(cfg.get('shop_color'))} ➜ **{color_label(value)}**")

        await interaction.response.send_modal(_ColorModal(default=cfg.get("shop_color"), on_done=on_done))
    return cb


def _cb_gold_lock(author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await send_gold_error(interaction)
    return cb


class _ImageModal(discord.ui.Modal):
    def __init__(self, *, on_done):
        super().__init__(title="🖼️ Image de la boutique (Gold+)")
        self._on_done = on_done
        self.value_input = discord.ui.TextInput(
            label="Lien de l'image (https)", max_length=512,
            placeholder="https://cdn.discordapp.com/… ou https://i.imgur.com/…",
        )
        self.add_item(self.value_input)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_done(interaction, self.value_input.value)


def _cb_edit_image(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        if not is_gold(guild_id):
            await send_gold_error(interaction)
            return

        async def on_done(inter: Interaction, raw: str):
            if not await check(inter):
                return
            if not is_gold(guild_id):
                await send_gold_error(inter)
                return
            url = (raw or "").strip()
            if not is_valid_image_url(url):
                await inter.response.send_message(view=error_container(
                    "Lien **invalide** : il faut un lien **https** vers une image "
                    "(Discord, Imgur, ou qui finit par .png, .jpg, .jpeg, .gif, .webp)."
                ), ephemeral=True)
                return
            await save_eco_config(guild_id, {"shop_image_url": url})
            await _rerender(inter, guild_id, author_id)
            await _log(inter, "**Image** : ajoutée")

        await interaction.response.send_modal(_ImageModal(on_done=on_done))
    return cb


def _cb_clear_image(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_eco_config(guild_id, {"shop_image_url": None})
        await _rerender(interaction, guild_id, author_id)
        await _log(interaction, "**Image** : retirée")
    return cb


def _cb_preview(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        # L'image est téléchargée et recadrée : on répond d'abord (3 s maximum pour Discord).
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = await build_shop_view(interaction.guild, interaction.user)
        if view is None:
            await interaction.followup.send(view=error_container(
                "Aucun article en vente : l'aperçu sera disponible quand un article sera visible (/eco articles)."
            ), ephemeral=True)
            return
        await interaction.followup.send(view=view, files=view.files(), ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())
    return cb


def _cb_reset_ask(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.edit_message(view=create_reset_confirm_view(guild_id, author_id))
    return cb


def _cb_reset_confirm(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_eco_config(guild_id, {"shop_title": None, "shop_description": None,
                                         "shop_color": None, "shop_image_url": None})
        await _rerender(interaction, guild_id, author_id)
        await _log(interaction, "**Tout réinitialisé** (affichage GuideOn)")
    return cb


def _cb_back(guild_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _rerender(interaction, guild_id, author_id)
    return cb
