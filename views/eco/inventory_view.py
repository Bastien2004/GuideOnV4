"""
views/eco/inventory_view.py — /eco inventaire [membre].

Affiche les achats actifs d'un membre : objets (regroupés par nom), rôles,
rôles temporaires et boosts en cours. Pour son propre inventaire, un menu
« Utiliser un objet » permet d'utiliser un objet utilisable : après
confirmation, l'objet quitte l'inventaire et le staff est prévenu dans le
salon des logs économie.
"""

from __future__ import annotations

import logging
from collections import OrderedDict

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, LayoutView, Select, Separator, TextDisplay

from utils.container_universel import error_container
from views.eco.eco_style import eco_container, info_container, success_container
from utils.managers.eco_log_manager import log_item_use
from utils.managers.eco_manager import EcoError, load_eco_config
from utils.managers.eco_shop_manager import get_inventory, select_emoji, use_item

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import boost_label, item_title

log = logging.getLogger(__name__)

EMOJI_VALIDER = "<:valider:1495444292867723284>"
EMOJI_ANNULER = "<:annuler:1495444256754761979>"


def _ts(dt) -> int:
    return int(dt.timestamp())


def _group_items(purchases: list[dict]) -> "OrderedDict[tuple, list[dict]]":
    groups: OrderedDict[tuple, list[dict]] = OrderedDict()
    for p in purchases:
        if p["item_type"] == "item":
            groups.setdefault((p["item_name"], p["item_emoji"], p["usable"]), []).append(p)
    return groups


async def build_inventory_view(guild: discord.Guild, target: discord.abc.User, viewer_id: int) -> LayoutView:
    purchases = await get_inventory(guild.id, target.id)
    view = BaseLayoutView(owner_id=viewer_id, timeout=300)
    container = eco_container()
    container.add_item(TextDisplay(f"# 🎒 Inventaire de {target.mention}"))
    container.add_item(Separator())

    if not purchases:
        container.add_item(TextDisplay("-# 🐦 Rien pour l'instant. Fais un tour dans la **/eco shop** !"))
        view.add_item(container)
        return view

    sections: list[str] = []
    groups = _group_items(purchases)
    if groups:
        lines = []
        for (name, emoji, usable), items in groups.items():
            count = f" ×{len(items)}" if len(items) > 1 else ""
            tag = " · *utilisable*" if usable else ""
            lines.append(f"{item_title({'name': name, 'emoji': emoji})}{count}{tag}")
        sections.append("### 📦 Objets\n" + "\n".join(lines))

    roles = [p for p in purchases if p["item_type"] == "role"]
    if roles:
        sections.append("### 🎭 Rôles achetés\n" + "\n".join(
            f"<@&{p['role_id']}> · {item_title(p, name_key='item_name', emoji_key='item_emoji')}" for p in roles
        ))

    temp = [p for p in purchases if p["item_type"] == "temp_role"]
    if temp:
        sections.append("### ⏳ Rôles temporaires\n" + "\n".join(
            f"<@&{p['role_id']}> · fin <t:{_ts(p['expires_at'])}:R>" for p in temp
        ))

    boosts = [p for p in purchases if p["item_type"] == "boost"]
    if boosts:
        sections.append("### 🚀 Boosts actifs\n" + "\n".join(
            f"{boost_label(p.get('boost_target'))} **x{p['multiplier']}** · fin <t:{_ts(p['expires_at'])}:R>" for p in boosts
        ))

    container.add_item(TextDisplay("\n\n".join(sections)))

    usable_groups = [(key, items) for key, items in groups.items() if key[2]]
    if target.id == viewer_id and usable_groups:
        container.add_item(Separator())
        select = Select(placeholder="✨ Utiliser un objet", min_values=1, max_values=1, options=[
            SelectOption(
                label=(name + (f" (×{len(items)})" if len(items) > 1 else ""))[:100],
                value=str(items[0]["id"]),
                emoji=select_emoji(emoji),
            )
            for (name, emoji, _), items in usable_groups[:25]
        ])
        select.callback = _cb_pick_item(guild, viewer_id)
        container.add_item(ActionRow(select))

    view.add_item(container)
    return view


def _cb_pick_item(guild: discord.Guild, user_id: int):
    async def cb(interaction: Interaction):
        purchase_id = int(interaction.data["values"][0])
        cfg = await load_eco_config(guild.id)
        if not cfg.get("log_channel_id"):
            await interaction.response.send_message(view=error_container(
                "Les administrateurs n'ont pas encore choisi de **salon** pour traiter les objets.\n"
                "-# ➥ Il se règle dans /eco config (salon des logs)."
            ), ephemeral=True)
            return
        items = [p for p in await get_inventory(guild.id, user_id) if p["id"] == purchase_id]
        if not items:
            await interaction.response.send_message(view=error_container("Cet objet n'est **plus** dans ton inventaire."), ephemeral=True)
            return
        await interaction.response.send_message(view=EcoUseConfirmView(guild, user_id, items[0]), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    return cb


class EcoUseConfirmView(BaseLayoutView):
    def __init__(self, guild: discord.Guild, user_id: int, purchase: dict):
        super().__init__(owner_id=user_id, timeout=60)
        self.guild, self.user_id, self.purchase = guild, user_id, purchase
        self._handled = False
        container = eco_container()
        container.add_item(TextDisplay(
            f"### ✨ Utiliser {item_title(purchase, name_key='item_name', emoji_key='item_emoji')} ?\n"
            "-# L'objet quittera ton inventaire et le staff sera prévenu."
        ))
        ok = Button(label="Utiliser", style=ButtonStyle.success, emoji=EMOJI_VALIDER)
        ok.callback = self._on_confirm
        no = Button(label="Annuler", style=ButtonStyle.secondary, emoji=EMOJI_ANNULER)
        no.callback = self._on_cancel
        container.add_item(ActionRow(ok, no))
        self.add_item(container)

    async def _on_cancel(self, interaction: Interaction) -> None:
        self._handled = True
        self.stop()
        await interaction.response.edit_message(view=info_container("Utilisation **annulée**."))

    async def _on_confirm(self, interaction: Interaction) -> None:
        if self._handled:
            await interaction.response.defer()
            return
        self._handled = True
        self.stop()
        try:
            used = await use_item(self.guild.id, self.user_id, self.purchase["id"])
        except EcoError as exc:
            await interaction.response.edit_message(view=error_container(str(exc)))
            return
        except Exception:
            log.exception("[ECO_SHOP] Utilisation échouée (guild=%s, purchase=%s)", self.guild.id, self.purchase["id"])
            await interaction.response.edit_message(view=error_container("Impossible d'utiliser cet **objet**."))
            return
        await interaction.response.defer()
        notified = await log_item_use(self.guild, self.user_id, used)
        title = item_title(used, name_key="item_name", emoji_key="item_emoji")
        if notified:
            view = success_container(f"Tu as utilisé {title} : le **staff** a été prévenu.")
        else:
            view = error_container(
                f"{title} est utilisé, mais je n'ai pas pu prévenir le staff.\n"
                f"-# ➥ Préviens un administrateur (achat n°{used['id']})."
            )
        await interaction.edit_original_response(view=view)

