"""
views/dev/boutique_view.py — /dev boutique : recherche, cadeaux et fins d'abonnement.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

import discord
from discord import ButtonStyle, SelectOption
from discord.ui import ActionRow, Button, Label, Modal, Select, Separator, TextDisplay, TextInput

from utils.boutique.effects import date_label, guild_label, role_label, schedule_effects
from utils.container_universel import send_ephemeral, success_container, warning_container
from utils.db.models.boutique import ShopRole
from utils.managers import boutique_subscription_manager as subs
from utils.managers.boutique_manager import get_ids_sync
from utils.perm_check import has_grade_check
from utils.system_colors import system_container
from views._components.base_view import BaseLayoutView
from views.boutique.boutique_view import end_label

log = logging.getLogger(__name__)

MAX_DAYS = 3650
MAX_SHOWN = 10
SOURCE_SHORT = {subs.SOURCE_SITE: "payé", subs.SOURCE_MANUAL: "offert", subs.SOURCE_VIP: "inclus VIP",
                subs.SOURCE_LEGACY: "historique"}
_EVENT_EMOJI = {"ajout": "🟢", "renouvellement": "🔁", "résiliation": "🟠", "fin": "🔴"}


def parse_days(raw: str) -> Optional[int]:
    """Nombre de jours, None si vide (= sans fin). ValueError si invalide."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= MAX_DAYS:
        raise ValueError(f"La durée doit être un nombre de jours entre **1** et **{MAX_DAYS}** (vide = sans fin).")
    return int(raw)


# ============================================================
# 📊 Vue d'ensemble (sans identifiant)
# ============================================================

def build_overview_view(bot, data: dict, events: list[dict]) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    c = system_container("dev")
    c.add_item(TextDisplay("# 🛒 Boutique GuideOn"))
    c.add_item(Separator())
    lines = []
    for role in ShopRole:
        counts = data["counts"][role]
        detail = " · ".join(f"{n} {SOURCE_SHORT.get(src, src)}" for src, n in sorted(counts.items())) or "aucun"
        lines.append(f"{role_label(role)} : **{len(get_ids_sync(role))}** accès\n-# {detail}")
    c.add_item(TextDisplay("### 📊 Accès actifs\n" + "\n".join(lines)))
    c.add_item(Separator())

    alerts = [f"⏳ **{data['ending_soon']}** accès se termine(nt) dans les 7 jours."] if data["ending_soon"] else []
    if data["late"]:
        alerts.append(f"⚠️ **{data['late']}** abonnement(s) payé(s) sans nouvelle du site après l'échéance "
                      f"(coupés après {subs.GRACE.days} jours).")
    legacy = sum(data["counts"][r].get(subs.SOURCE_LEGACY, 0) for r in ShopRole)
    if legacy:
        alerts.append(f"🗂️ **{legacy}** accès d'avant la mise à jour : origine à confirmer (cadeau ou abonnement).")
    absent = [gid for gid in get_ids_sync(ShopRole.GOLD_PLUS) if bot.get_guild(int(gid)) is None]
    if absent:
        shown = ", ".join(f"`{g}`" for g in absent[:5]) + ("…" if len(absent) > 5 else "")
        alerts.append(f"👻 **{len(absent)}** Gold+ sur un serveur où GuideOn n'est plus : {shown}")
    if alerts:
        c.add_item(TextDisplay("### 🔔 À regarder\n" + "\n".join(alerts)))
        c.add_item(Separator())

    c.add_item(TextDisplay("### 📜 Derniers changements\n" + (_events_text(events) or "-# Aucun pour le moment.")))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# `/dev boutique id:` pour gérer un serveur ou un membre\n-# GuideOn Studio"))
    view.add_item(c)
    return view


def _events_text(events: list[dict]) -> str:
    return "\n".join(
        f"{_EVENT_EMOJI.get(e['action'], '•')} <t:{int(e['at'].timestamp())}:R> **{e['action']}** · {e['role']} · "
        f"`{e['discord_id']}` · {SOURCE_SHORT.get(e['source'], e['source'])}"
        + (f"\n-# {e['detail']}" + (f" · par <@{e['actor_id']}>" if e["actor_id"] else "")
           if e["detail"] or e["actor_id"] else "")
        for e in events
    )


# ============================================================
# 🎁 Modal : offrir un accès
# ============================================================

class GiftModal(Modal, title="Offrir un accès"):
    def __init__(self, view: "DevBoutiqueView") -> None:
        super().__init__()
        self.parent_view = view
        roles = (ShopRole.VIP,) if view.is_user else (ShopRole.GOLD_PLUS, ShopRole.AVATAR_PERSO)
        self.role = Select(options=[SelectOption(label=r.value, value=r.value, default=r is roles[0]) for r in roles])
        self.days = TextInput(required=False, max_length=4, placeholder="30")
        self.note = TextInput(required=False, max_length=200, placeholder="Partenaire, concours…")
        self.add_item(Label(text="Offre", component=self.role))
        self.add_item(Label(text="Durée en jours", description="Vide = sans date de fin", component=self.days))
        self.add_item(Label(text="Note interne", component=self.note))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            days = parse_days(self.days.value)
        except ValueError as exc:
            await send_ephemeral(interaction, warning_container(str(exc)))
            return
        role = next(r for r in ShopRole if r.value == self.role.values[0])
        view = self.parent_view
        await view.apply(interaction, lambda: subs.open_subscription(
            role, view.target_id, subs.SOURCE_MANUAL, actor_id=interaction.user.id,
            payer_id=view.target_id if role is ShopRole.VIP else None,
            expires_at=subs.utcnow() + timedelta(days=days) if days else None,
            note=self.note.value.strip() or None),
            f"**{role.value}** offert " + (f"pour **{days} jours**." if days else "**sans date de fin**."))


# ============================================================
# 🔎 Fiche d'un serveur ou d'un membre
# ============================================================

class DevBoutiqueView(BaseLayoutView):
    def __init__(self, *, bot, requester_id: int, target_id: str, is_user: bool, name: str) -> None:
        super().__init__(owner_id=requester_id, timeout=300)
        self.bot, self.target_id, self.is_user, self.name = bot, target_id, is_user, name
        self.subs: list[dict] = []
        self.events: list[dict] = []

    async def load(self) -> "DevBoutiqueView":
        self.subs = await subs.list_subscriptions(either_id=self.target_id)
        self.events = await subs.list_events(self.target_id, limit=6)
        self._build()
        return self

    def _line(self, sub: dict) -> str:
        text = f"{role_label(sub['role'])} · **{SOURCE_SHORT.get(sub['source'], sub['source'])}** · {end_label(sub)}"
        extra = []
        if sub["discord_id"] != self.target_id:
            extra.append(f"pour {guild_label(self.bot, sub['discord_id'])}" if sub["role"] is not ShopRole.VIP
                         else f"pour <@{sub['discord_id']}>")
        if sub["payer_id"] and sub["payer_id"] != self.target_id:
            extra.append(f"payeur <@{sub['payer_id']}>")
        if sub["reference"] and sub["source"] == subs.SOURCE_SITE:
            extra.append(f"réf. `{sub['reference']}`")
        if sub["granted_by"]:
            extra.append(f"par <@{sub['granted_by']}>")
        if sub["note"]:
            extra.append(discord.utils.escape_markdown(sub["note"]))
        extra.append(f"depuis {date_label(sub['created_at'])}")
        return f"`#{sub['id']}` {text}\n-# " + " · ".join(extra)

    def _build(self) -> None:
        self.clear_items()
        c = system_container("dev")
        c.add_item(TextDisplay(f"# 🛒 {'Membre' if self.is_user else 'Serveur'} : "
                               f"{discord.utils.escape_markdown(self.name)}\n-# `{self.target_id}`"))
        c.add_item(Separator())
        shown = self.subs[:MAX_SHOWN]
        body = "\n".join(self._line(s) for s in shown) or "-# Aucun accès actif."
        if len(self.subs) > MAX_SHOWN:
            body += f"\n-# Et {len(self.subs) - MAX_SHOWN} autre(s)."
        c.add_item(TextDisplay(f"### ✅ Accès actifs ({len(self.subs)})\n{body}"[:2600]))
        if shown:
            select = Select(placeholder="Terminer un accès…", options=[SelectOption(
                label=f"#{s['id']} · {s['role'].value} · {SOURCE_SHORT.get(s['source'], s['source'])}",
                value=str(s["id"]),
                description="⚠️ Payé : pense à arrêter le paiement sur le site" if s["source"] == subs.SOURCE_SITE
                else None) for s in shown])
            select.callback = self._make_end(select)
            c.add_item(ActionRow(select))
        c.add_item(Separator())
        c.add_item(TextDisplay(f"### 📜 Historique\n{_events_text(self.events) or '-# Aucun changement enregistré.'}"[:1200]))
        c.add_item(Separator())
        gift = Button(label="Offrir un accès", emoji="🎁", style=ButtonStyle.success)
        gift.callback = self._gift
        c.add_item(ActionRow(gift))
        c.add_item(Separator())
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _gift(self, interaction: discord.Interaction) -> None:
        if await self._allowed(interaction):
            await interaction.response.send_modal(GiftModal(self))

    def _make_end(self, select: Select):
        async def callback(interaction: discord.Interaction) -> None:
            if not await self._allowed(interaction):
                return
            sub_id = int(select.values[0])
            paid = any(s["id"] == sub_id and s["source"] == subs.SOURCE_SITE for s in self.subs)
            await self.apply(
                interaction, lambda: subs.close_by_id(sub_id, "Terminé par l'équipe", actor_id=interaction.user.id),
                f"Accès `#{sub_id}` **terminé**." + (
                    "\n-# ⚠️ Le bot n'arrête pas le paiement PayPal : fais-le aussi sur le site." if paid else ""))
        return callback

    async def _allowed(self, interaction: discord.Interaction) -> bool:
        """Grade revérifié à chaque action : il a pu être retiré depuis l'ouverture."""
        return await has_grade_check(interaction, "equipe_guideon.dev", "gérer la **boutique**")

    async def apply(self, interaction: discord.Interaction, action, message: str) -> None:
        await interaction.response.defer()
        try:
            changes = await action()
        except subs.ShopSubscriptionError as exc:
            await interaction.followup.send(view=warning_container(exc.message), ephemeral=True)
            return
        schedule_effects(self.bot, changes)
        await self.load()
        await interaction.edit_original_response(view=self)
        await interaction.followup.send(view=success_container(message), ephemeral=True)
