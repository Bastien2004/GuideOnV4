"""
views/eco/inv_admin_view.py — /eco inv_admin <membre> : gérer l'inventaire d'un membre (admin, privé).

  - ➕ Ajouter : un article de /eco articles (même masqué), OFFERT : gratuit,
    sans toucher au stock ni à la limite par membre. Le rôle est donné ; si
    Discord refuse, l'ajout est annulé.
  - ➖ Retirer : un élément de l'inventaire, sans remboursement. Le rôle est
    retiré s'il n'est plus dû par un autre élément.
  - 🗑️ Réinitialiser : vide tout l'inventaire (confirmation dans l'interface).

Chaque action est journalisée dans les logs économie.
"""
from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, Select, Separator, TextDisplay

from utils.container_universel import error_container
from utils.eco_inventory import give_granted_role, remove_items_roles
from utils.managers.eco_log_manager import log_inventory_change
from utils.managers.eco_manager import EcoError
from utils.managers.eco_shop_manager import (
    TYPE_LABELS, get_inventory, get_item, grant_item, list_items, reset_inventory, revoke_purchase, select_emoji,
)
from utils.perm_admin import is_admin

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import boost_label, item_title, safe_text
from views.eco.eco_style import eco_container

log = logging.getLogger(__name__)

SOURCE_LABELS = {"shop": "acheté", "admin": "offert", "drop": "drop"}
LIST_MAX = 20


def _describe(p: dict) -> str:
    parts = [TYPE_LABELS.get(p["item_type"], (p["item_type"], ""))[0], SOURCE_LABELS.get(p.get("source") or "shop", "acheté")]
    if p["item_type"] == "boost":
        parts[0] = f"{boost_label(p.get('boost_target'))} x{p.get('multiplier')}"
    if p.get("expires_at"):
        parts.append(f"fin <t:{int(p['expires_at'].timestamp())}:R>")
    return " · ".join(parts)


async def create_inv_admin_view(guild: discord.Guild, target: discord.Member, author_id: Optional[int], *,
                                notice: Optional[str] = None) -> BaseLayoutView:
    inventory = await get_inventory(guild.id, target.id)
    items = await list_items(guild.id)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = eco_container()
    c.add_item(TextDisplay(f"# 🎒 Inventaire de {safe_text(target.display_name)}\n-# {target.mention} · gestion admin"))
    c.add_item(Separator())
    if notice:
        c.add_item(TextDisplay(notice))
        c.add_item(Separator())

    if inventory:
        lines = [f"➥ {item_title(p, name_key='item_name', emoji_key='item_emoji')} · {_describe(p)}" for p in inventory[:LIST_MAX]]
        if len(inventory) > LIST_MAX:
            lines.append(f"-# … et {len(inventory) - LIST_MAX} autre(s).")
        c.add_item(TextDisplay(f"**{len(inventory)}** élément{'s' if len(inventory) > 1 else ''} :\n" + "\n".join(lines)))
    else:
        c.add_item(TextDisplay("-# 🐦 Inventaire vide."))
    c.add_item(Separator())

    if items:
        add = Select(placeholder="➕ Ajouter un article (offert)", options=[
            SelectOption(label=i["name"][:100], value=str(i["id"]), emoji=select_emoji(i.get("emoji")),
                         description=(TYPE_LABELS.get(i["type"], (i["type"], ""))[0]
                                      + ("" if i["enabled"] else " · masqué"))[:100])
            for i in items[:25]
        ])
        add.callback = _cb_add(guild, target.id, author_id, add)
        c.add_item(ActionRow(add))
    else:
        c.add_item(TextDisplay("-# Aucun article : crée-en avec /eco articles pour pouvoir en offrir."))

    if inventory:
        rem = Select(placeholder="➖ Retirer un élément", options=[
            SelectOption(label=p["item_name"][:100], value=str(p["id"]), emoji=select_emoji(p.get("item_emoji")),
                         description=_describe(p).split(" · fin")[0][:100])
            for p in inventory[:25]
        ])
        rem.callback = _cb_remove(guild, target.id, author_id, rem)
        c.add_item(ActionRow(rem))

    reset = Button(label="Réinitialiser l'inventaire", style=ButtonStyle.danger,
                   emoji="<:recharger:1495444327629852703>", disabled=not inventory)
    reset.callback = _cb_reset_ask(guild, target.id, author_id)
    c.add_item(ActionRow(reset))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# Ajout offert : gratuit, hors stock et hors limite · Retrait sans remboursement · GuideOn Studio"))
    view.add_item(c)
    return view


def create_reset_confirm_view(guild: discord.Guild, target_id: int, author_id: Optional[int], count: int) -> BaseLayoutView:
    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = eco_container()
    c.add_item(TextDisplay("# ⚠️ Réinitialiser l'inventaire"))
    c.add_item(Separator())
    c.add_item(TextDisplay(
        f"Retirer les **{count}** élément(s) de l'inventaire de <@{target_id}> ?\n"
        "-# Sans remboursement. Les rôles donnés par ces éléments sont retirés."
    ))
    ok = Button(label="Réinitialiser", style=ButtonStyle.danger, emoji="<:recharger:1495444327629852703>")
    ok.callback = _cb_reset_confirm(guild, target_id, author_id)
    no = Button(label="Annuler", style=ButtonStyle.secondary)
    no.callback = _cb_back(guild, target_id, author_id)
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


async def _member(interaction: Interaction, guild: discord.Guild, target_id: int) -> Optional[discord.Member]:
    member = guild.get_member(target_id)
    if member is None:
        await interaction.response.send_message(view=error_container("Ce membre n'est **plus sur le serveur**."), ephemeral=True)
    return member


async def _show(interaction: Interaction, guild, member, author_id, notice: Optional[str] = None) -> None:
    view = await create_inv_admin_view(guild, member, author_id, notice=notice)
    await interaction.response.edit_message(view=view, allowed_mentions=discord.AllowedMentions.none())


async def _log(guild, **kw) -> None:
    try:
        await log_inventory_change(guild, **kw)
    except Exception:
        log.exception("[ECO_INV_ADMIN] Log impossible (guild=%s)", guild.id)


def _cb_add(guild: discord.Guild, target_id: int, author_id, select: Select):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        member = await _member(interaction, guild, target_id)
        if member is None:
            return
        try:
            item_id = int(select.values[0])
        except (IndexError, ValueError):
            return
        item = await get_item(guild.id, item_id)
        if item is None:
            await interaction.response.send_message(view=error_container("Cet article **n'existe plus**."), ephemeral=True)
            return
        try:
            purchase = await grant_item(guild.id, member.id, item_id,
                                        member_role_ids=[r.id for r in member.roles], source="admin")
        except EcoError as exc:
            await interaction.response.send_message(view=error_container(str(exc)), ephemeral=True)
            return
        problem = await give_granted_role(guild, member, purchase, reason=f"Inventaire : article offert par {interaction.user}")
        if problem:
            await interaction.response.send_message(view=error_container(f"Ajout **annulé** : {problem}"), ephemeral=True)
            return
        await _show(interaction, guild, member, author_id,
                    f"✅ {item_title(item)} **ajouté** à l'inventaire.")
        await _log(guild, actor_id=interaction.user.id, target_id=member.id, action="add", purchases=[purchase])
    return cb


def _cb_remove(guild: discord.Guild, target_id: int, author_id, select: Select):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        member = await _member(interaction, guild, target_id)
        if member is None:
            return
        try:
            purchase_id = int(select.values[0])
        except (IndexError, ValueError):
            return
        removed = await revoke_purchase(guild.id, purchase_id)
        if removed is None or removed["user_id"] != member.id:
            await interaction.response.send_message(view=error_container("Cet élément n'est **plus dans l'inventaire**."), ephemeral=True)
            return
        failed = await remove_items_roles(guild, member.id, [removed], reason=f"Inventaire : retiré par {interaction.user}")
        notice = f"✅ {item_title(removed, name_key='item_name', emoji_key='item_emoji')} **retiré** de l'inventaire."
        if failed:
            notice += f"\n-# ⚠️ Je n'ai pas pu retirer le rôle <@&{failed[0]}> : à retirer à la main."
        await _show(interaction, guild, member, author_id, notice)
        await _log(guild, actor_id=interaction.user.id, target_id=member.id, action="remove", purchases=[removed])
    return cb


def _cb_reset_ask(guild: discord.Guild, target_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        count = len(await get_inventory(guild.id, target_id))
        await interaction.response.edit_message(view=create_reset_confirm_view(guild, target_id, author_id, count))
    return cb


def _cb_reset_confirm(guild: discord.Guild, target_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        member = await _member(interaction, guild, target_id)
        if member is None:
            return
        removed = await reset_inventory(guild.id, member.id)
        failed = await remove_items_roles(guild, member.id, removed, reason=f"Inventaire réinitialisé par {interaction.user}")
        notice = f"✅ Inventaire **réinitialisé** : {len(removed)} élément(s) retiré(s)."
        if failed:
            notice += "\n-# ⚠️ Rôle(s) à retirer à la main : " + ", ".join(f"<@&{r}>" for r in failed)
        await _show(interaction, guild, member, author_id, notice)
        if removed:
            await _log(guild, actor_id=interaction.user.id, target_id=member.id, action="reset", purchases=removed)
    return cb


def _cb_back(guild: discord.Guild, target_id: int, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        member = await _member(interaction, guild, target_id)
        if member is None:
            return
        await _show(interaction, guild, member, author_id)
    return cb
