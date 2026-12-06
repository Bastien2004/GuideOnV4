"""
views/giveaway/blacklist_view.py — Interface du /giveaway blacklist.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, LayoutView, Separator, TextDisplay

from utils.container_universel import error_container, info_container
from utils.perm_admin import is_admin
from utils.managers.giveaway_manager import (
    add_to_blacklist,
    get_blacklist,
    remove_from_blacklist,
    remove_user_from_active_giveaways,
)

from views._components.user_select import UserSelect
from utils.system_colors import system_container

log = logging.getLogger(__name__)


# ============================================================
# ⚙️ Paramètres
# ============================================================

PER_PAGE = 10
MAX_REASON_LENGTH = 500
MAX_DURATION_DAYS = 365 * 10


# ============================================================
# 😂 Emojis
# ============================================================

EMOJI_PRECEDENT = "<:precedent:1515658763913138236>"
EMOJI_SUIVANT = "<:suivant:1515658825913339904>"
EMOJI_AJOUTER = "<:valider:1495444292867723284>"
EMOJI_RETIRER = "<:supprimer:1495444051623809075>"
EMOJI_REFRESH = "<:recharger:1495444327629852703>"
EMOJI_BACK = "<:retour:1515658955190308995>"
EMOJI_ANNULER = "<:annuler:1495444256754761979>"

# ============================================================
# ⛏️ Fonctions utilitaires
# ============================================================

def _fmt_expires(expires_at: Optional[datetime]) -> str:
    if expires_at is None:
        return "**Permanente**"
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return f"Jusqu'au <t:{int(expires_at.timestamp())}:f>"


def _parse_duration_days(s: str) -> Optional[int]:
    s = s.strip()
    if not s or s == "0":
        return None
    m = re.fullmatch(r"(\d+)d?", s.lower())
    if not m:
        return None
    n = int(m.group(1))
    if n <= 0 or n > MAX_DURATION_DAYS:
        return None
    return n


async def _log_blacklist(guild_id: int, moderator_id: int, target_id: int, action: str, extra: Optional[str] = None) -> None:
    try:
        from utils.managers.mod_log_manager import log_mod_action
        await log_mod_action(guild_id, action, moderator_id, target_id, "Blacklist giveaway", extra=extra)
    except Exception:
        log.exception("[Giveaway] Log blacklist impossible (guild=%s)", guild_id)


async def _after_blacklist_add(guild: discord.Guild, user_id: int, moderator_id: int, reason: Optional[str], days: Optional[int]) -> None:
    """Retire le membre de tous les giveaways en cours du serveur."""

    try:
        from utils.giveaway_logic import schedule_panel_refresh
        affected = await remove_user_from_active_giveaways(guild.id, user_id)
        for gid in affected:
            schedule_panel_refresh(guild, gid, delay=2.0)

    except Exception:
        log.exception("[Giveaway] Retrait des participations du membre blacklisté impossible (guild=%s)", guild.id)
        affected = []
    detail = f"Durée : {f'{days} jour(s)' if days else 'définitive'}"
    
    if reason:
        detail += f"\nRaison : {reason[:300]}"
    
    if affected:
        detail += f"\nRetiré de {len(affected)} giveaway(s) en cours"

    await _log_blacklist(guild.id, moderator_id, user_id, "Ajout à la blacklist giveaway", detail)


# ============================================================
# 🧩 Interface principale
# ============================================================

class BlacklistView(LayoutView):
    """Panneau de gestion de la blacklist giveaway."""

    def __init__(self, guild: discord.Guild, entries: list[dict], owner_id: int, page: int = 0):

        super().__init__(timeout=600)
        self.guild = guild
        self.entries = entries
        self.owner_id = owner_id
        self.page = page
        self.total_pages = max(1, (len(entries) + PER_PAGE - 1) // PER_PAGE)
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** peut utiliser ce menu."),
                ephemeral=True,
            )
            return False
        
        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur**."),
                ephemeral=True,
            )
            return False
        return True

    def _build(self):
        container = system_container("giveaway")

        container.add_item(TextDisplay("# <:interdit:1539589224049807430> Blacklist giveaway"))
        container.add_item(Separator())

        if not self.entries:
            container.add_item(TextDisplay("-# <:AI:1547703102273093633> Aucun utilisateur blacklist sur ce serveur."))
        else:
            start = self.page * PER_PAGE
            end = start + PER_PAGE
            page_items = self.entries[start:end]

            lines = []
            for entry in page_items:
                uid = entry["user_id"]
                reason = entry.get("reason") or "`aucune raison spécifiée`"
                exp = _fmt_expires(entry.get("expires_at"))
                added_by = entry.get("added_by")
                lines.append(
                    f"-# 👤 <@{uid}>\n"
                    f"-# ↳ {reason}\n"
                    f"-# ↳ {exp} · ajouté par <@{added_by}>"
                )
            container.add_item(TextDisplay("\n".join(lines)))
            container.add_item(Separator())

            if self.total_pages > 1:
                btn_prev = Button(emoji=EMOJI_PRECEDENT, style=ButtonStyle.secondary,
                                  disabled=(self.page == 0))
                btn_prev.callback = self._on_prev
                btn_page = Button(
                    label=f"Page {self.page + 1} / {self.total_pages}",
                    style=ButtonStyle.secondary, disabled=True,
                )
                btn_next = Button(emoji=EMOJI_SUIVANT, style=ButtonStyle.secondary,
                                  disabled=(self.page >= self.total_pages - 1))
                btn_next.callback = self._on_next
                container.add_item(ActionRow(btn_prev, btn_page, btn_next))
                container.add_item(Separator())


        btn_add = Button(label="Ajouter", style=ButtonStyle.success, emoji=EMOJI_AJOUTER)
        btn_add.callback = self._on_add
        btn_remove = Button(label="Retirer", style=ButtonStyle.danger, emoji=EMOJI_RETIRER)
        btn_remove.callback = self._on_remove
        btn_refresh = Button(label="Rafraîchir", style=ButtonStyle.secondary, emoji=EMOJI_REFRESH)
        btn_refresh.callback = self._on_refresh
        container.add_item(ActionRow(btn_add, btn_remove, btn_refresh))

        container.add_item(Separator())
        container.add_item(TextDisplay("-# GuideOn Studio"))

        self.add_item(container)


    async def _reload(self, interaction: Interaction):
        """Recharge la blacklist depuis la DB et redessine la vue."""
        entries = await get_blacklist(self.guild.id, include_expired=False)
        new_view = BlacklistView(
            guild=self.guild, entries=entries, owner_id=self.owner_id,
            page=min(self.page, max(0, (len(entries) - 1) // PER_PAGE)),
        )
        if interaction.response.is_done():
            await interaction.edit_original_response(view=new_view)
        else:
            await interaction.response.edit_message(view=new_view)

    async def _on_prev(self, interaction: Interaction):
        self.page = max(0, self.page - 1)
        new_view = BlacklistView(
            guild=self.guild, entries=self.entries,
            owner_id=self.owner_id, page=self.page,
        )
        await interaction.response.edit_message(view=new_view)

    async def _on_next(self, interaction: Interaction):
        self.page = min(self.total_pages - 1, self.page + 1)
        new_view = BlacklistView(
            guild=self.guild, entries=self.entries,
            owner_id=self.owner_id, page=self.page,
        )
        await interaction.response.edit_message(view=new_view)

    async def _on_refresh(self, interaction: Interaction):
        await interaction.response.defer()
        await self._reload(interaction)


    async def _on_add(self, interaction: Interaction):
        async def back_to_main(back_inter: Interaction):
            entries = await get_blacklist(self.guild.id, include_expired=False)
            new_view = BlacklistView(
                guild=self.guild, entries=entries,
                owner_id=self.owner_id, page=0,
            )
            await back_inter.response.edit_message(view=new_view)

        async def on_user_select(sel: Interaction, user_ids: list[int]):
            if not user_ids:
                return
            uid = user_ids[0]
            if uid == sel.user.id:
                await sel.response.send_message(
                    view=error_container("Tu ne peux pas te **blacklist toi-même**."),
                    ephemeral=True,
                )
                return
            member = sel.guild.get_member(uid)
            if member is not None and member.bot:
                await sel.response.send_message(
                    view=error_container("Les **bots** ne peuvent pas être blacklist."),
                    ephemeral=True,
                )
                return

            async def on_submit(inter: Interaction, reason: str, duration: str):
                reason = reason.strip() or None
                days = _parse_duration_days(duration)
                expires_at = (datetime.now(timezone.utc) + timedelta(days=days)) if days else None
                try:
                    await add_to_blacklist(
                        sel.guild.id, uid,
                        added_by=sel.user.id,
                        reason=reason,
                        expires_at=expires_at,
                    )
                except Exception:
                    log.exception("[GIVEAWAY] Échec de la blacklist d'un membre (guild=%s, user=%s)", sel.guild.id, uid)
                    await inter.response.send_message(
                        view=error_container("Erreur lors de l'**ajout** à la blacklist."),
                        ephemeral=True,
                    )
                    return

                await _after_blacklist_add(sel.guild, uid, sel.user.id, reason, days)
                entries = await get_blacklist(self.guild.id, include_expired=False)
                new_view = BlacklistView(
                    guild=self.guild, entries=entries,
                    owner_id=self.owner_id, page=0,
                )
                await inter.response.edit_message(view=new_view)

            modal = _BlacklistAddModal(
                title=f"<:interdit:1539589224049807430> Blacklist {uid}",
                on_submit=on_submit,
            )
            await sel.response.send_modal(modal)

        select = UserSelect(
            placeholder="Sélectionner un utilisateur",
            on_select=on_user_select, min_values=1, max_values=1,
        )
        btn_cancel = Button(label="Annuler", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
        btn_cancel.callback = back_to_main

        temp = LayoutView(timeout=120)
        c = system_container("giveaway")
        c.add_item(TextDisplay("# <:ajouter:1515658880913139200> Ajouter à la blacklist"))
        c.add_item(TextDisplay("-# Sélectionne l'utilisateur à blacklister."))
        c.add_item(Separator())
        c.add_item(ActionRow(select))
        c.add_item(Separator())
        c.add_item(ActionRow(btn_cancel))
        temp.add_item(c)
        await interaction.response.edit_message(view=temp)

    async def _on_remove(self, interaction: Interaction):
        if not self.entries:
            await interaction.response.send_message(
                view=info_container("Aucun membre n'est blacklisté sur ce serveur."),
                ephemeral=True,
            )
            return

        async def back_to_main(back_inter: Interaction):
            entries = await get_blacklist(self.guild.id, include_expired=False)
            new_view = BlacklistView(
                guild=self.guild, entries=entries,
                owner_id=self.owner_id, page=0,
            )
            await back_inter.response.edit_message(view=new_view)

        async def on_user_select(sel: Interaction, user_ids: list[int]):
            if not user_ids:
                return
            uid = user_ids[0]
            removed = await remove_from_blacklist(sel.guild.id, uid)
            if removed:
                await _log_blacklist(sel.guild.id, sel.user.id, uid, "Retrait de la blacklist giveaway")
            if not removed:
                empty = LayoutView(timeout=120)
                c = system_container("giveaway")
                c.add_item(TextDisplay("# <:supprimer:1495444051623809075> Retrait"))
                c.add_item(Separator())
                c.add_item(TextDisplay(
                    f"-# <:info:1495443961144152094> <@{uid}> n'était **pas** dans la blacklist."
                ))
                c.add_item(Separator())
                btn_back = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
                btn_back.callback = back_to_main
                c.add_item(ActionRow(btn_back))
                empty.add_item(c)
                await sel.response.edit_message(view=empty)
                return

            entries = await get_blacklist(self.guild.id, include_expired=False)
            new_view = BlacklistView(
                guild=self.guild, entries=entries,
                owner_id=self.owner_id, page=0,
            )
            await sel.response.edit_message(view=new_view)

        select = UserSelect(
            placeholder="Sélectionner l'utilisateur à retirer",
            on_select=on_user_select, min_values=1, max_values=1,
        )
        btn_cancel = Button(label="Annuler", style=ButtonStyle.secondary, emoji=EMOJI_ANNULER)
        btn_cancel.callback = back_to_main

        temp = LayoutView(timeout=120)
        c = system_container("giveaway")
        c.add_item(TextDisplay("# <:supprimer:1495444051623809075> Retirer de la blacklist"))
        c.add_item(TextDisplay("-# Sélectionne l'utilisateur à retirer."))
        c.add_item(Separator())
        c.add_item(ActionRow(select))
        c.add_item(Separator())
        c.add_item(ActionRow(btn_cancel))
        temp.add_item(c)
        await interaction.response.edit_message(view=temp)


# ============================================================
# 💻 Modal de sélection
# ============================================================

class _BlacklistAddModal(discord.ui.Modal):
    """Modal avec 2 champs : raison (optionnelle) + durée en jours (optionnelle)."""

    def __init__(self, title: str, on_submit):
        super().__init__(title=title)
        self._on_submit = on_submit
        self.reason_input = discord.ui.TextInput(
            label="Raison (optionnel)",
            placeholder="Ex : Non respect du règlement",
            required=False,
            max_length=MAX_REASON_LENGTH,
            style=discord.TextStyle.paragraph,
        )
        self.duration_input = discord.ui.TextInput(
            label="Durée en jours (vide = permanent)",
            placeholder="Ex : 30",
            required=False,
            max_length=6,
            style=discord.TextStyle.short,
        )
        self.add_item(self.reason_input)
        self.add_item(self.duration_input)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_submit(
            interaction,
            self.reason_input.value or "",
            self.duration_input.value or "",
        )


# ======================================================
# ⚒️ Commande
# ======================================================

class GiveawayBlacklistView:
    @classmethod
    async def create(cls, guild: discord.Guild, owner_id: int) -> LayoutView:
        entries = await get_blacklist(guild.id, include_expired=False)
        return BlacklistView(guild=guild, entries=entries, owner_id=owner_id)