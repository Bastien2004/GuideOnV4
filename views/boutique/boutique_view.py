"""
views/boutique/boutique_view.py — Interface de /boutique (accès et abonnements du membre).
"""
from __future__ import annotations

from typing import Optional

import discord
from discord import ButtonStyle
from discord.ui import ActionRow, Button, Section, Separator, TextDisplay

from utils.boutique.effects import date_label, guild_label, role_label, schedule_effects
from utils.container_universel import send_ephemeral, success_container, warning_container
from utils.db.models.boutique import ShopRole
from utils.managers import boutique_subscription_manager as subs
from utils.managers.boutique_manager import is_avatar_perso_id, is_gold_id, is_vip_id
from utils.settings import settings
from utils.system_colors import system_container
from views._components.base_view import BaseLayoutView

ICON_OK = "<:valider:1495444292867723284>"
ICON_NO = "<:annuler:1495444256754761979>"
ICON_DELETE = "<:supprimer:1495444051623809075>"

MAX_SUBSCRIPTIONS_SHOWN = 8


def end_label(sub: dict) -> str:
    """« se renouvelle le… », « se termine le… »"""
    end = sub["expires_at"]
    if sub["source"] == subs.SOURCE_VIP:
        return "inclus dans un VIP"
    if end is None:
        return "sans date de fin"
    return f"se renouvelle le {date_label(end)}" if subs.renews(sub) else f"se termine le {date_label(end)}"


class BoutiqueView(BaseLayoutView):
    """Mon VIP, le Gold+ de ce serveur, mes abonnements et mes Gold+ à attribuer."""

    def __init__(self, *, bot, guild: discord.Guild, member: discord.Member) -> None:
        super().__init__(owner_id=member.id, timeout=300)
        self.bot, self.guild, self.member = bot, guild, member
        self.mine: list[dict] = []
        self.vip_subs: list[dict] = []
        self.guild_subs: list[dict] = []

    @classmethod
    async def create(cls, *, bot, guild: discord.Guild, member: discord.Member) -> "BoutiqueView":
        view = cls(bot=bot, guild=guild, member=member)
        await view.load()
        return view

    async def load(self) -> None:
        self.mine = await subs.list_subscriptions(payer_id=self.member.id)
        self.vip_subs = [s for s in await subs.list_subscriptions(discord_id=self.member.id)
                         if s["role"] is ShopRole.VIP]
        self.guild_subs = await subs.list_subscriptions(discord_id=self.guild.id)
        self._build()

    # ============================================================
    # 🧱 Construction
    # ============================================================

    def _is_admin(self) -> bool:
        return self.member.guild_permissions.administrator or self.member.id == self.guild.owner_id

    def _vip_text(self) -> str:
        if not is_vip_id(self.member.id):
            return f"{ICON_NO} **VIP** : non actif"
        best = next((s for s in self.vip_subs if s["expires_at"] is None or subs.renews(s)), None) \
            or max(self.vip_subs, key=lambda s: s["expires_at"], default=None)
        return f"{ICON_OK} **VIP** : actif" + (f"\n-# {end_label(best).capitalize()}" if best else "")

    def _guild_text(self) -> str:
        lines = [f"{ICON_OK if is_gold_id(self.guild.id) else ICON_NO} **Gold+** : "
                 + ("actif" if is_gold_id(self.guild.id) else "non actif")]
        if is_avatar_perso_id(self.guild.id):
            lines.append(f"{ICON_OK} **Avatar Perso** : actif")
        # Qui paie et jusqu'à quand : seulement pour les administrateurs.
        if self._is_admin():
            for sub in self.guild_subs[:4]:
                who = f" · <@{sub['payer_id']}>" if sub["payer_id"] else ""
                lines.append(f"-# {sub['role'].value} : {end_label(sub)}{who}")
        return "\n".join(lines)

    def _build(self) -> None:
        self.clear_items()
        c = system_container("premium")
        c.add_item(TextDisplay("# 🛒 Boutique GuideOn"))
        c.add_item(Separator())
        c.add_item(TextDisplay(f"### 👤 Ton compte\n{self._vip_text()}"))
        c.add_item(Separator())
        c.add_item(TextDisplay(f"### 🏠 {discord.utils.escape_markdown(self.guild.name)}\n{self._guild_text()}"))
        c.add_item(Separator())

        paid = [s for s in self.mine if s["source"] != subs.SOURCE_VIP]
        if paid:
            lines = []
            for sub in paid[:MAX_SUBSCRIPTIONS_SHOWN]:
                target = "" if sub["role"] is ShopRole.VIP else f" · {guild_label(self.bot, sub['discord_id'])}"
                lines.append(f"{role_label(sub['role'])}{target}\n-# {end_label(sub).capitalize()}")
            if len(paid) > MAX_SUBSCRIPTIONS_SHOWN:
                lines.append(f"-# Et {len(paid) - MAX_SUBSCRIPTIONS_SHOWN} autre(s) sur ton espace client.")
            c.add_item(TextDisplay("### 🧾 Tes abonnements\n" + "\n".join(lines)))
            c.add_item(Separator())

        self._build_slots(c)

        c.add_item(ActionRow(
            Button(label="Voir les offres", emoji="🛒", style=ButtonStyle.link, url=settings.shop_url),
            Button(label="Mon espace client", emoji="🧾", style=ButtonStyle.link, url=settings.account_url),
        ))
        c.add_item(Separator())
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    def _build_slots(self, c) -> None:
        slots = [s for s in self.mine if s["source"] == subs.SOURCE_VIP]
        limit = subs.slots_limit()
        if not slots and (limit == 0 or not is_vip_id(self.member.id)):
            return
        if not settings.vip_slots_in_bot:
            # Attribués sur le site. Pas de « 1/3 » : le bot ne connaît que ceux que le site lui déclare.
            lines = [f"✨ {guild_label(self.bot, s['discord_id'])}" for s in slots]
            c.add_item(TextDisplay(f"### 🎁 Tes {limit} Gold+ inclus\n"
                                   + "".join(f"{line}\n" for line in lines)
                                   + "-# Choisis tes serveurs depuis ton **espace client**."))
            c.add_item(Separator())
            return
        c.add_item(TextDisplay(f"### 🎁 Tes Gold+ inclus ({len(slots)}/{limit})\n"
                               "-# Ton VIP te permet d'offrir Gold+ à tes serveurs."))
        for sub in slots:
            btn = Button(label="Retirer", style=ButtonStyle.danger, emoji=ICON_DELETE)
            btn.callback = self._release(sub["discord_id"])
            c.add_item(Section(TextDisplay(f"✨ {guild_label(self.bot, sub['discord_id'])}"), accessory=btn))
        if len(slots) < limit and not is_gold_id(self.guild.id):
            allowed = self._is_admin()
            btn = Button(label="Attribuer", style=ButtonStyle.success, emoji="✨", disabled=not allowed)
            btn.callback = self._assign
            hint = "Les avantages arrivent tout de suite." if allowed \
                else "Il faut être administrateur de ce serveur."
            c.add_item(Section(TextDisplay(f"**Passer ce serveur en Gold+**\n-# {hint}"), accessory=btn))
        c.add_item(Separator())

    # ============================================================
    # 🖱️ Actions
    # ============================================================

    async def _assign(self, interaction: discord.Interaction) -> None:
        """Seulement si settings.vip_slots_in_bot (le bouton n'existe pas sinon)."""
        # Relu maintenant : les droits ont pu changer depuis l'ouverture.
        member = self.guild.get_member(interaction.user.id)
        if member is not None:
            self.member = member
        if member is None or not self._is_admin():
            await send_ephemeral(interaction, warning_container("Il faut être **administrateur** de ce serveur."))
            return
        await self._apply(interaction, lambda: subs.assign_slot(interaction.user.id, self.guild.id),
                          "Ce serveur est maintenant **Gold+** ✨")

    def _release(self, guild_id: str):
        async def callback(interaction: discord.Interaction) -> None:
            await self._apply(interaction, lambda: subs.release_slot(interaction.user.id, guild_id),
                              "Gold+ **retiré** : ton emplacement est de nouveau libre.")
        return callback

    async def _apply(self, interaction: discord.Interaction, action, message: str) -> None:
        await interaction.response.defer()
        problem: Optional[str] = None
        try:
            schedule_effects(self.bot, await action())
        except subs.ShopSubscriptionError as exc:
            problem = exc.message
        await self.load()
        await interaction.edit_original_response(view=self)
        await interaction.followup.send(
            view=warning_container(problem) if problem else success_container(message), ephemeral=True)
