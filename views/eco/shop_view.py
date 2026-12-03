"""
views/eco/shop_view.py — Catalogue public /eco shop + confirmation d'achat.

Le catalogue est public (envoyé sans ping) : n'importe quel membre peut
choisir un article dans le menu. La confirmation, elle, est éphémère et
réservée à celui qui achète. L'achat réel (débit, stock, inventaire) est
fait par eco_shop_manager.purchase() au clic sur « Acheter », qui refait
toutes les vérifications ; le rôle est donné ensuite, et l'achat est
remboursé automatiquement si Discord refuse.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord import ButtonStyle, Interaction, SelectOption
from discord.ui import ActionRow, Button, Container, LayoutView, Select, Separator, TextDisplay

from utils.container_universel import error_container, info_container
from utils.managers.eco_log_manager import log_purchase, log_refund
from utils.managers.eco_manager import DAILY_COOLDOWN, EcoError, _as_aware_utc, get_balance, load_eco_config, money
from utils.managers.eco_shop_manager import (
    TYPE_LABELS,
    check_purchase,
    get_item,
    list_items,
    purchase,
    refund_purchase,
    select_emoji,
    shop_role_problem,
)

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import boost_label, item_conditions, item_effect, item_title, safe_text, shop_line

log = logging.getLogger(__name__)

PER_PAGE = 6  # 6 articles max par page : reste sous la limite de 4000 caractères d'un message
SHOP_TIMEOUT = 600
CONFIRM_TIMEOUT = 60
EMOJI_VALIDER = "<:valider:1495444292867723284>"
EMOJI_ANNULER = "<:annuler:1495444256754761979>"


# ============================================================
# 🛒 Catalogue (public)
# ============================================================

class EcoShopView(BaseLayoutView):
    """Catalogue paginé + menu « Acheter » utilisable par tout le monde."""

    def __init__(self, *, guild: discord.Guild, items: list[dict], cfg: dict, page: int = 0):
        super().__init__(owner_id=None, timeout=SHOP_TIMEOUT)
        self.guild, self.items, self.cfg = guild, items, cfg
        self.total_pages = max(1, (len(items) + PER_PAGE - 1) // PER_PAGE)
        self.page = min(page, self.total_pages - 1)
        self._build()

    def _build(self) -> None:
        self.clear_items()
        container = Container()
        container.add_item(TextDisplay(f"# 🛒 Boutique · {safe_text(self.cfg['currency_name'])}"))
        container.add_item(Separator())

        chunk = self.items[self.page * PER_PAGE:(self.page + 1) * PER_PAGE]
        container.add_item(TextDisplay("\n\n".join(shop_line(i, self.cfg, self.guild) for i in chunk)))
        container.add_item(Separator())

        if self.total_pages > 1:
            prev_btn = Button(emoji="<:precedent:1515658763913138236>", style=ButtonStyle.secondary,
                              disabled=self.page == 0)
            prev_btn.callback = self._prev
            next_btn = Button(emoji="<:suivant:1515658825913339904>", style=ButtonStyle.secondary,
                              disabled=self.page >= self.total_pages - 1)
            next_btn.callback = self._next
            container.add_item(TextDisplay(f"-# Page {self.page + 1} / {self.total_pages}"))
            container.add_item(ActionRow(prev_btn, next_btn))

        select = Select(placeholder="🛒 Acheter un article", min_values=1, max_values=1, options=[
            SelectOption(
                label=i["name"][:100],
                value=str(i["id"]),
                description=f"{money(i['price'], self.cfg)} · {(boost_label(i.get('boost_target')) if i['type'] == 'boost' else TYPE_LABELS[i['type']][0])}"[:100]
                if not self.cfg["currency_symbol"].startswith("<")
                else f"{i['price']:,} {self.cfg['currency_name']} · {(boost_label(i.get('boost_target')) if i['type'] == 'boost' else TYPE_LABELS[i['type']][0])}".replace(",", " ")[:100],
                emoji=select_emoji(i.get("emoji")),
            )
            for i in self.items[:25]
        ])
        select.callback = self._on_select
        container.add_item(ActionRow(select))
        container.add_item(TextDisplay("-# /eco inventaire pour voir tes achats · GuideOn Studio"))
        self.add_item(container)

    async def _prev(self, interaction: Interaction) -> None:
        self.page = max(0, self.page - 1)
        self._build()
        await interaction.response.edit_message(view=self, allowed_mentions=discord.AllowedMentions.none())

    async def _next(self, interaction: Interaction) -> None:
        self.page = min(self.total_pages - 1, self.page + 1)
        self._build()
        await interaction.response.edit_message(view=self, allowed_mentions=discord.AllowedMentions.none())

    async def _on_select(self, interaction: Interaction) -> None:
        item_id = int(interaction.data["values"][0])
        view = await build_purchase_confirm(interaction, item_id)
        await interaction.response.send_message(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        if isinstance(view, EcoShopConfirmView):
            try:
                view.message = await interaction.original_response()
            except discord.HTTPException:
                pass
        # Remet le menu à zéro : sinon re-choisir le même article ne déclenche rien.
        if self.message is not None:
            try:
                self._build()
                await self.message.edit(view=self, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass


def _sellable(guild: discord.Guild, item: dict, exp_enabled: bool) -> bool:
    """Retire du catalogue ce qui ne peut pas fonctionner : rôle supprimé, boost d'EXP sans système d'EXP."""
    if item["type"] in ("role", "temp_role"):
        return item.get("role_id") is not None and guild.get_role(item["role_id"]) is not None
    if item["type"] == "boost" and item.get("boost_target") == "exp":
        return exp_enabled
    return True


async def _exp_enabled(guild_id: int) -> bool:
    from utils.managers.exp_manager import load_exp_config
    try:
        return bool((await load_exp_config(guild_id)).get("enabled", False))
    except Exception:
        return False


async def build_shop_view(guild: discord.Guild) -> Optional[EcoShopView]:
    exp_on = await _exp_enabled(guild.id)
    items = [i for i in await list_items(guild.id, enabled_only=True) if _sellable(guild, i, exp_on)]
    if not items:
        return None
    cfg = await load_eco_config(guild.id)
    return EcoShopView(guild=guild, items=items, cfg=cfg)


# ============================================================
# 💳 Confirmation d'achat (éphémère)
# ============================================================

async def build_purchase_confirm(interaction: Interaction, item_id: int) -> LayoutView:
    """Récapitulatif d'achat pour ce membre, ou message d'erreur si l'achat est impossible."""
    guild, member = interaction.guild, interaction.user
    item = await get_item(guild.id, item_id)
    if item is None or not item["enabled"]:
        return error_container("Cet article n'est **plus disponible**.")
    cfg = await load_eco_config(guild.id)
    account = await get_balance(guild.id, member.id)
    balance = account["balance"]

    if item["type"] in ("role", "temp_role"):
        problem = shop_role_problem(guild, guild.get_role(item["role_id"]) if item.get("role_id") else None)
        if problem:
            log.warning("[ECO_SHOP] Article %s : rôle invendable (%s)", item_id, problem)
            return error_container("Cet article est **temporairement indisponible** (rôle mal configuré).\n"
                                   "-# Préviens un administrateur.")
    if item["type"] == "boost" and item.get("boost_target") == "exp" and not await _exp_enabled(guild.id):
        return error_container("Le système d'**EXP** est désactivé sur ce serveur : ce boost ne rapporterait rien.")
    problem = await check_purchase(guild.id, member.id, item, member_role_ids=[r.id for r in getattr(member, "roles", [])])
    if problem:
        return error_container(problem)
    if balance < item["price"]:
        return error_container(
            f"Il te manque **{money(item['price'] - balance, cfg)}** pour acheter {item_title(item)}.\n"
            f"-# ➥ Ton solde : {money(balance, cfg)}"
        )
    return EcoShopConfirmView(guild=guild, buyer=member, item=item, balance=balance, cfg=cfg,
                              note=_boost_note(item, account.get("last_daily_at")))


def _boost_note(item: dict, last_daily_at) -> Optional[str]:
    """Boost : prévient si le boost se terminerait avant le prochain /eco daily (il ne servirait à rien)."""
    if item["type"] != "boost" or not item.get("duration_seconds"):
        return None
    if item.get("boost_target") == "exp":
        return "💡 Tes gains d'**EXP** (messages et vocal) seront multipliés dès l'achat."
    now = datetime.now(timezone.utc)
    boost_end = now + timedelta(seconds=item["duration_seconds"])
    next_daily = _as_aware_utc(last_daily_at) + DAILY_COOLDOWN if last_daily_at else now
    if next_daily > boost_end:
        return (f"⚠️ Ton prochain /eco daily n'est disponible que <t:{int(next_daily.timestamp())}:R> : "
                "ce boost sera **terminé** avant, il ne te rapporterait rien.")
    if next_daily <= now:
        return "💡 Ton /eco daily est disponible : fais-le **après** l'achat pour profiter du boost."
    return f"💡 Ton prochain /eco daily (<t:{int(next_daily.timestamp())}:R>) profitera du boost."


class EcoShopConfirmView(BaseLayoutView):
    def __init__(self, *, guild: discord.Guild, buyer: discord.abc.User, item: dict, balance: int, cfg: dict,
                 note: Optional[str] = None):
        super().__init__(owner_id=buyer.id, timeout=CONFIRM_TIMEOUT)
        self.guild, self.buyer, self.item, self.cfg = guild, buyer, item, cfg
        self._handled = False

        container = Container()
        container.add_item(TextDisplay("# 🛒 Confirmer l'achat"))
        container.add_item(Separator())
        lines = [
            f"**Article** : {item_title(item)}",
            f"**Effet** : {item_effect(item, guild)}",
            f"**Prix** : **{money(item['price'], cfg)}**",
        ]
        cond = item_conditions(item)
        if cond:
            lines.append("-# " + " · ".join(cond))
        lines.append(f"-# ➥ Ton solde : {money(balance, cfg)} ➜ **{money(balance - item['price'], cfg)}**")
        if note:
            lines.append(note)
        container.add_item(TextDisplay("\n".join(lines)))
        container.add_item(Separator())
        btn_ok = Button(label="Acheter", style=ButtonStyle.success, emoji=EMOJI_VALIDER)
        btn_ok.callback = self._on_confirm
        btn_no = Button(label="Annuler", style=ButtonStyle.secondary, emoji=EMOJI_ANNULER)
        btn_no.callback = self._on_cancel
        container.add_item(ActionRow(btn_ok, btn_no))
        self.add_item(container)

    async def _finish(self, interaction: Interaction, view) -> None:
        self.stop()
        if interaction.response.is_done():
            await interaction.edit_original_response(view=view, allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.response.edit_message(view=view, allowed_mentions=discord.AllowedMentions.none())

    async def _on_cancel(self, interaction: Interaction) -> None:
        if self._handled:
            await interaction.response.defer()
            return
        self._handled = True
        await self._finish(interaction, info_container("Achat **annulé**."))

    async def _on_confirm(self, interaction: Interaction) -> None:
        if self._handled:
            await interaction.response.defer()
            return
        self._handled = True

        member = self.guild.get_member(self.buyer.id) or interaction.user
        role_ids = [r.id for r in getattr(member, "roles", [])]
        try:
            result = await purchase(self.guild.id, member.id, self.item["id"], member_role_ids=role_ids,
                                    expected_price=self.item["price"])
        except EcoError as exc:
            await self._finish(interaction, error_container(str(exc)))
            return
        except Exception:
            log.exception("[ECO_SHOP] Achat échoué (guild=%s, user=%s, item=%s)", self.guild.id, member.id, self.item["id"])
            await self._finish(interaction, error_container("Impossible d'effectuer l'**achat**. Réessaie plus tard."))
            return

        p = result.purchase
        if p.get("role_id"):
            await interaction.response.defer()
            role = self.guild.get_role(p["role_id"])
            problem = shop_role_problem(self.guild, role)
            if problem is None:
                try:
                    await member.add_roles(role, reason=f"Boutique : achat de {p['item_name']}")
                except discord.HTTPException:
                    problem = "Discord a refusé l'attribution du rôle."
            if problem is not None:
                new_balance = await refund_purchase(self.guild.id, p["id"], reason="rôle impossible à donner")
                await log_refund(self.guild, member.id, p, "rôle impossible à donner")
                await self._finish(interaction, error_container(
                    "Je n'ai pas pu te donner le **rôle** : tu as été **remboursé**.\n"
                    f"-# ➥ Solde : {money(new_balance or result.old_balance, self.cfg)} · préviens un administrateur."
                ))
                return

        await self._finish(interaction, self._success_view(result))
        await log_purchase(self.guild, member.id, result)

    def _success_view(self, result) -> LayoutView:
        p, cfg = result.purchase, self.cfg
        view = LayoutView(timeout=None)
        container = Container()
        container.add_item(TextDisplay(f"# {EMOJI_VALIDER} Achat effectué"))
        container.add_item(Separator())
        lines = [f"Tu as acheté {item_title(p, name_key='item_name', emoji_key='item_emoji')} "
                 f"pour **{money(p['price'], cfg)}**."]
        if p["item_type"] == "role":
            lines.append(f"🎭 Le rôle <@&{p['role_id']}> t'a été donné.")
        elif p["item_type"] == "temp_role":
            lines.append(f"⏳ Le rôle <@&{p['role_id']}> t'a été donné jusqu'à <t:{int(p['expires_at'].timestamp())}:f>.")
        elif p["item_type"] == "boost":
            what = "Tes gains d'EXP sont multipliés" if p.get("boost_target") == "exp" else "Ton /eco daily est multiplié"
            lines.append(f"🚀 {what} par **{p['multiplier']}** jusqu'à "
                         f"<t:{int(p['expires_at'].timestamp())}:f>.")
        else:
            lines.append("📦 L'objet est rangé dans ton **/eco inventaire**"
                         + (" : utilise-le quand tu veux." if p["usable"] else "."))
        lines.append(f"-# ➥ Nouveau solde : **{money(result.new_balance, cfg)}**")
        container.add_item(TextDisplay("\n".join(lines)))
        view.add_item(container)
        return view
