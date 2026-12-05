"""
views/eco/top_view.py — Statistiques du système d'économie (/eco top, admin, privé).

  - Argent en circulation, nombre de comptes, moyenne, médiane, plus riche.
  - Aujourd'hui (depuis minuit, heure de Paris) : argent créé par source
    (daily, messages, vocal, drops, ajouts admin, remboursements), retiré,
    dépensé en boutique, échangé entre membres.
  - Inventaires : éléments détenus, par article (nombre et détenteurs).
"""
from __future__ import annotations

from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Separator, TextDisplay

from utils.container_universel import error_container
from utils.managers.eco_manager import economy_stats, load_eco_config, money
from utils.managers.eco_shop_manager import TYPE_LABELS, inventory_summary
from utils.perm_admin import is_admin

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import safe_text
from views.eco.eco_style import eco_container

INVENTORY_LINES = 15


def _present_ids(guild: discord.Guild) -> Optional[set[int]]:
    """Membres présents si le bot connaît toute la liste (sinon : pas de filtre)."""
    if guild.chunked and len(guild.members) >= (guild.member_count or 0):
        return {m.id for m in guild.members}
    return None


async def create_top_view(guild: discord.Guild, author_id: Optional[int]) -> BaseLayoutView:
    cfg = await load_eco_config(guild.id)
    present = _present_ids(guild)
    st = await economy_stats(guild.id, present_ids=present)
    inv = await inventory_summary(guild.id, present_ids=present)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    c = eco_container()
    c.add_item(TextDisplay(f"# 📊 Statistiques de l'économie\n-# {safe_text(guild.name)}"))
    c.add_item(Separator())

    richest = st["richest"]
    lines = [
        f"💰 **En circulation** : {money(st['circulation'], cfg)}",
        f"👥 **Membres avec de l'argent** : {st['accounts']}",
        f"📈 **Moyenne** : {money(st['average'], cfg)} · **Médiane** : {money(st['median'], cfg)}",
    ]
    if richest:
        lines.append(f"🏆 **Plus riche** : <@{richest[0]}> ({money(richest[1], cfg)})")
    c.add_item(TextDisplay("### 🏦 Vue d'ensemble\n" + "\n".join(lines)))
    c.add_item(Separator())

    ct = st["created_today"]
    sources = [
        ("🎁 Daily", ct["daily"], f" ({st['dailies_today']} réclamé{'s' if st['dailies_today'] > 1 else ''})"),
        ("💬 Messages", ct["messages"], ""),
        ("🎙️ Vocal", ct["voice"], ""),
        ("🎉 Drops", ct["drop"], ""),
        ("🛠️ Ajouts admin", ct["admin_add"], ""),
        ("↩️ Remboursements", ct["refund"], ""),
    ]
    today = [f"**Distribué** : **{money(st['created_today_total'], cfg)}**"]
    today += [f"-# ➥ {label} : {money(v, cfg)}{extra}" for label, v, extra in sources if v]
    today += [
        f"**Dépensé en boutique** : {money(st['spent_today'], cfg)}",
        f"**Retiré par les admins** : {money(st['removed_today'], cfg)}",
        f"**Dons entre membres** : {money(st['transfers_today'], cfg)}",
    ]
    c.add_item(TextDisplay("### 🗓️ Aujourd'hui\n-# Depuis minuit (heure de Paris).\n" + "\n".join(today)))
    c.add_item(Separator())

    total_items = sum(g["count"] for g in inv)
    if inv:
        inv_lines = [
            f"{g['emoji'] + ' ' if g['emoji'] else ''}**{safe_text(g['name'])}** ×{g['count']}"
            f" · {TYPE_LABELS.get(g['type'], (g['type'], ''))[0]}"
            f" · {g['holders']} membre{'s' if g['holders'] > 1 else ''}"
            for g in inv[:INVENTORY_LINES]
        ]
        if len(inv) > INVENTORY_LINES:
            inv_lines.append(f"-# … et {len(inv) - INVENTORY_LINES} autre(s) article(s).")
        inv_txt = f"**{total_items}** élément{'s' if total_items > 1 else ''} dans les inventaires :\n" + "\n".join(inv_lines)
    else:
        inv_txt = "-# Aucun élément dans les inventaires."
    c.add_item(TextDisplay("### 🎒 Inventaires\n" + inv_txt))
    c.add_item(Separator())

    btn = Button(label="Actualiser", style=ButtonStyle.secondary, emoji="🔄")
    btn.callback = _cb_refresh(author_id)
    c.add_item(ActionRow(btn))
    c.add_item(TextDisplay("-# Membres partis non comptés · GuideOn Studio"))
    view.add_item(c)
    return view


def _cb_refresh(author_id: Optional[int]):
    async def cb(interaction: Interaction):
        if author_id is not None and interaction.user.id != author_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** de la commande peut utiliser ce __menu__."), ephemeral=True)
            return
        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur** pour effectuer cette **action**."), ephemeral=True)
            return
        await interaction.response.edit_message(view=await create_top_view(interaction.guild, author_id),
                                                allowed_mentions=discord.AllowedMentions.none())
    return cb
