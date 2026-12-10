"""
views/ngstaff/config_rank_view.py — Dashboard de configuration du système de
rank/derank, multi-serveurs (ex-views/alpha/config_alpha_view.py).

Réorganisation (Paul, 2026-08-22, retour utilisateur) : le salon "Stafflist"
(content_stafflist_channel_id) existait déjà dans NGRankConfig mais n'avait
JAMAIS de contrôle dans cette interface — impossible à configurer, ce qui
faisait échouer /ngstaff stafflist ("système non configuré") même quand tout
le reste (salons rank/journaliste, rôles, emoji) était bien réglé. Ajouté
dans _SalonsView. Le bouton "🎖️ Statuts" est intégré ici (et non plus comme
entrée séparée du tableau de bord /ngstaff config) : les statuts secondaires
sont un sous-réglage du système Rank/Derank, au même titre que les grades.
"""

from __future__ import annotations

import logging

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, LayoutView, Separator, TextDisplay

from utils.managers.ng_rank_config_manager import load_rank_config, save_rank_config
from utils.ng_server_display import get_server_display_name
from views._components.channel_select import ChannelSelect
from views._components.role_select import RoleSelect
from utils.system_colors import system_container
from utils.role_safety import assignable_role_problem
from utils.container_universel import error_container

# Refonte multi-serveurs phase 11 : ce fichier servait à l'origine à la fois
# /alpha config_alpha (dashboard="alpha", toujours server="alpha") et
# /ngstaff config (dashboard="ngstaff", server résolu dynamiquement). La
# commande /alpha config_alpha a depuis été supprimée — /ngstaff config est
# le seul appelant restant, `dashboard` vaut donc toujours "ngstaff" en
# pratique. Le marqueur `dashboard` est conservé pour le bouton "Tableau de
# bord" (branche "alpha" désormais morte mais inoffensive, nomenclature
# nettoyée, Paul, 2026-08-22).

log = logging.getLogger(__name__)


# ── Helpers d'affichage ──────────────────────────────────────

def _ch(val: int | None) -> str:
    return f"<#{val}>" if val else "`Non configuré`"

def _role(val: int | None) -> str:
    return f"<@&{val}>" if val else "`Non configuré`"


# ════════════════════════════════════════════════════════════
# 🏠 Vue principale
# ════════════════════════════════════════════════════════════

class ConfigRankView(LayoutView):
    """Dashboard principal — aperçu de la config + boutons de section."""

    def __init__(
        self, guild_id: int, server: str, cfg: dict, owner_id: int, *, dashboard: str = "alpha"
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.server = server
        self.cfg = cfg
        self.owner_id = owner_id
        self.dashboard = dashboard
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Seul l'auteur peut utiliser ce menu.", ephemeral=True
            )
            return False
        return True

    def _build(self) -> None:
        cfg = self.cfg
        c = system_container("ng")
        c.add_item(TextDisplay(f"# <:parametre:1495444004328706059> Config {get_server_display_name(self.server)} — Système Rank"))
        c.add_item(Separator())

        c.add_item(TextDisplay(
            f"__**<:salons:1508535670333902999> Salons**__\n"
            f"➢ **Rank/Derank** : {_ch(cfg.get('rank_channel_id'))}\n"
            f"➢ **Stafflist** : {_ch(cfg.get('content_stafflist_channel_id'))}\n"
            f"➢ **Journalistes** *(optionnel)* : {_ch(cfg.get('journaliste_channel_id'))}\n\n"
            f"-# Salon développeurs : centralisé sur le serveur dev, plus ici."
        ))
        c.add_item(Separator())

        c.add_item(TextDisplay(
            f"__**<:notifier:1495444487206604833> Pings**__\n"
            f"➢ **Journaliste** *(optionnel)* : {_role(cfg.get('journaliste_ping_id'))}\n"
            f"➢ **Rank/Derank** *(optionnel)* : {_role(cfg.get('rank_ping_id'))}\n\n"
            f"-# Ping développeur : centralisé sur le serveur dev, plus ici."
        ))
        c.add_item(Separator())

        c.add_item(TextDisplay(
            f"**🎭 Rôles par grade**\n"
            f"• Guide : {_role(cfg.get('role_guide_id'))}\n"
            f"• Modo (test) : {_role(cfg.get('role_moderateur_test_id'))}\n"
            f"• Modo confirmé : {_role(cfg.get('role_moderateur_confirme_id'))}\n"
            f"• Modo+ : {_role(cfg.get('role_moderateur_plus_id'))}\n"
            f"• Super-Modo : {_role(cfg.get('role_super_moderateur_id'))}\n"
            f"• Admin : {_role(cfg.get('role_administrateur_id'))}\n"
            f"• 🔰 Rôle équipe (Guide → Modo+) : {_role(cfg.get('role_equipe_id'))}\n\n"
        ))
        c.add_item(Separator())

        c.add_item(TextDisplay(
            "**🎖️ Statuts secondaires** *(optionnel)*\n"
            "-# Journaliste/Affilié/Builder ou tout autre statut : librement "
            "définissables via le bouton « 🎖️ Statuts » ci-dessous."
        ))
        c.add_item(Separator())

        c.add_item(TextDisplay(
            f"**🎭 Emoji annonce** *(optionnel)*\n"
            f"• Réaction rank/derank : {cfg.get('rank_emoji') or '`Non configuré`'}"
        ))
        c.add_item(Separator())

        btn_salons  = Button(label="📡 Salons",  style=ButtonStyle.primary,   custom_id="cfg_salons")
        btn_pings   = Button(label="🔔 Pings",   style=ButtonStyle.primary,   custom_id="cfg_pings")
        btn_roles1  = Button(label="🎭 Rôles",   style=ButtonStyle.primary,   custom_id="cfg_roles1")
        btn_statuts = Button(label="🎖️ Statuts", style=ButtonStyle.primary,   custom_id="cfg_statuts")
        btn_emoji   = Button(label="🎭 Emoji annonce", style=ButtonStyle.secondary, custom_id="cfg_emoji")
        btn_back    = Button(label="↩️ Tableau de bord", style=ButtonStyle.secondary, custom_id="cfg_back_dash")
        btn_salons.callback  = self._on_salons
        btn_pings.callback   = self._on_pings
        btn_roles1.callback  = self._on_roles1
        btn_statuts.callback = self._on_statuts
        btn_emoji.callback   = self._on_emoji
        btn_back.callback    = self._on_back_dash

        c.add_item(ActionRow(btn_salons, btn_pings, btn_roles1))
        c.add_item(ActionRow(btn_statuts, btn_emoji, btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    # ── Callbacks de navigation ──────────────────────────────

    async def _on_back_dash(self, interaction: Interaction) -> None:
        if self.dashboard == "ngstaff":
            from views.ngstaff.config_dashboard_view import NGStaffConfigDashboardView
            await interaction.response.edit_message(
                view=NGStaffConfigDashboardView(self.guild_id, self.server, self.owner_id)
            )
        else:
            from views.alpha.config_dashboard_view import ConfigDashboardView
            await interaction.response.edit_message(
                view=ConfigDashboardView(self.guild_id, self.owner_id)
            )

    async def _on_salons(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=_SalonsView(self.guild_id, self.server, cfg, self.owner_id, dashboard=self.dashboard)
        )

    async def _on_pings(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=_PingsView(self.guild_id, self.server, cfg, self.owner_id, dashboard=self.dashboard)
        )

    async def _on_roles1(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=_RolesView(self.guild_id, self.server, cfg, self.owner_id, page=1, dashboard=self.dashboard)
        )

    async def _on_statuts(self, interaction: Interaction) -> None:
        from utils.managers.ng_statut_manager import list_statut_defs
        from views.ngstaff.config_statuts_view import NGStatutsConfigView
        statut_defs = await list_statut_defs(self.server)
        await interaction.response.edit_message(
            view=NGStatutsConfigView(
                self.guild_id, self.server, statut_defs, self.owner_id, dashboard=self.dashboard
            )
        )

    async def _on_emoji(self, interaction: Interaction) -> None:
        from views._components.text_modal import TextModal
        current = self.cfg.get("rank_emoji") or ""

        async def on_submit(inter: Interaction, value: str) -> None:
            cfg = await save_rank_config(self.server, rank_emoji=value.strip() or None)
            await inter.response.edit_message(
                view=ConfigRankView(self.guild_id, self.server, cfg, self.owner_id, dashboard=self.dashboard)
            )

        modal = TextModal(
            title="Emoji annonce rank/derank",
            label="Emoji (custom ou unicode, vide = désactiver)",
            placeholder="Ex: <:MonEmoji:1234567890123456789> ou 🎉",
            default=current,
            min_length=0,
            max_length=100,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)


# ════════════════════════════════════════════════════════════
# 📡 Sous-vue Salons
# ════════════════════════════════════════════════════════════

class _SalonsView(LayoutView):
    def __init__(
        self, guild_id: int, server: str, cfg: dict, owner_id: int, *, dashboard: str = "alpha"
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.server = server
        self.cfg = cfg
        self.owner_id = owner_id
        self.dashboard = dashboard
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        cfg = self.cfg
        c = system_container("ng")
        c.add_item(TextDisplay("## 📡 Configuration des Salons"))
        c.add_item(Separator())

        c.add_item(TextDisplay(f"**Salon rank/derank :** {_ch(cfg.get('rank_channel_id'))}"))
        c.add_item(ActionRow(ChannelSelect(
            placeholder="Choisir le salon rank/derank",
            on_select=lambda i, ch: self._save(i, "rank_channel_id", ch),
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )))

        c.add_item(TextDisplay(
            f"**Salon stafflist :** {_ch(cfg.get('content_stafflist_channel_id'))}\n"
            f"-# Requis pour `/ngstaff stafflist` — sans ce salon, la commande "
            f"répond « système non configuré »."
        ))
        c.add_item(ActionRow(ChannelSelect(
            placeholder="Choisir le salon stafflist",
            on_select=lambda i, ch: self._save(i, "content_stafflist_channel_id", ch),
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )))

        c.add_item(TextDisplay(f"**Salon journalistes** *(optionnel)* : {_ch(cfg.get('journaliste_channel_id'))}"))
        c.add_item(ActionRow(ChannelSelect(
            placeholder="Choisir le salon journalistes (optionnel)",
            on_select=lambda i, ch: self._save(i, "journaliste_channel_id", ch),
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )))

        c.add_item(TextDisplay(
            "-# Salon développeurs : centralisé sur le serveur dev de Paul "
            "pour tous les serveurs NG, ne se configure plus ici."
        ))

        c.add_item(Separator())
        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="salons_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _save(self, interaction: Interaction, field: str, value: int) -> None:
        self.cfg = await save_rank_config(self.server, **{field: value})
        await interaction.response.edit_message(
            view=_SalonsView(self.guild_id, self.server, self.cfg, self.owner_id, dashboard=self.dashboard)
        )

    async def _on_back(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=ConfigRankView(self.guild_id, self.server, cfg, self.owner_id, dashboard=self.dashboard)
        )


# ════════════════════════════════════════════════════════════
# 🔔 Sous-vue Pings
# ════════════════════════════════════════════════════════════

class _PingsView(LayoutView):
    def __init__(
        self, guild_id: int, server: str, cfg: dict, owner_id: int, *, dashboard: str = "alpha"
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.server = server
        self.cfg = cfg
        self.owner_id = owner_id
        self.dashboard = dashboard
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        cfg = self.cfg
        c = system_container("ng")
        c.add_item(TextDisplay("## 🔔 Configuration des Pings"))
        c.add_item(Separator())

        c.add_item(TextDisplay(
            f"**Ping journaliste** *(optionnel)* : {_role(cfg.get('journaliste_ping_id'))}\n"
            f"-# Rôle @mentionné dans le message d'affiche de rank/derank"
        ))
        c.add_item(ActionRow(RoleSelect(
            placeholder="Choisir le rôle @Journaliste (optionnel)",
            on_select=lambda i, ids: self._save(i, "journaliste_ping_id", ids[0]),
        )))

        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"**Ping rank/derank** *(optionnel)* : {_role(cfg.get('rank_ping_id'))}\n"
            f"-# Rôle @mentionné directement dans le message public de "
            f"rank/derank (celui posté dans le salon Rank/Derank — "
            f"« Félicitations à... »/« Bienvenue à... »/« Merci à... »)."
        ))
        c.add_item(ActionRow(RoleSelect(
            placeholder="Choisir le rôle à ping (optionnel)",
            on_select=lambda i, ids: self._save(i, "rank_ping_id", ids[0]),
        )))

        c.add_item(Separator())
        c.add_item(TextDisplay(
            "-# Ping développeur : centralisé sur le serveur dev de Paul "
            "pour tous les serveurs NG, ne se configure plus ici."
        ))

        c.add_item(Separator())
        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="pings_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _save(self, interaction: Interaction, field: str, value: int) -> None:
        self.cfg = await save_rank_config(self.server, **{field: value})
        await interaction.response.edit_message(
            view=_PingsView(self.guild_id, self.server, self.cfg, self.owner_id, dashboard=self.dashboard)
        )

    async def _on_back(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=ConfigRankView(self.guild_id, self.server, cfg, self.owner_id, dashboard=self.dashboard)
        )


# ════════════════════════════════════════════════════════════
# 🎭 Sous-vue Rôles par grade (paginée)
# ════════════════════════════════════════════════════════════

_ROLES_PAGES: list[list[tuple[str, str]]] = [
    # page 1 : grades inférieurs
    [
        ("role_guide_id",               "Guide"),
        ("role_moderateur_test_id",     "Modérateur (Test)"),
        ("role_moderateur_confirme_id", "Modérateur Confirmé"),
        ("role_moderateur_plus_id",     "Modérateur+"),
    ],
    # page 2 : grades supérieurs + rôle équipe transverse
    [
        ("role_super_moderateur_id",  "Super Modérateur"),
        ("role_administrateur_id",    "Administrateur"),
        ("role_equipe_id",            "🔰 Rôle équipe (Guide, Modo test/confirmé/+)"),
    ],
    # Statuts secondaires (journaliste/affilié/builder ou tout autre statut
    # défini pour ce serveur) : plus une page de rôles ici — chaque statut
    # porte désormais son propre role_id (NGStatutDef), configurable via le
    # bouton « 🎖️ Statuts » du tableau de bord Rank/Derank (Paul, 2026-08-22).
]
_TOTAL_PAGES = len(_ROLES_PAGES)


class _RolesView(LayoutView):
    def __init__(
        self,
        guild_id: int,
        server: str,
        cfg: dict,
        owner_id: int,
        page: int = 1,
        *,
        dashboard: str = "alpha",
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.server = server
        self.cfg = cfg
        self.owner_id = owner_id
        self.page = page  # 1 à _TOTAL_PAGES
        self.dashboard = dashboard
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        cfg = self.cfg
        page_idx = self.page - 1
        grades = _ROLES_PAGES[page_idx]

        c = system_container("ng")
        c.add_item(TextDisplay(f"## 🎭 Rôles par grade — page {self.page}/{_TOTAL_PAGES}"))
        c.add_item(Separator())

        for field, label in grades:
            c.add_item(TextDisplay(f"**{label} :** {_role(cfg.get(field))}"))
            c.add_item(ActionRow(RoleSelect(
                placeholder=f"Rôle Discord → {label}",
                on_select=self._make_save(field),
            )))

        c.add_item(Separator())

        # Navigation
        nav_buttons: list[Button] = []
        if self.page > 1:
            btn_prev = Button(label="◀ Page précédente", style=ButtonStyle.secondary, custom_id="roles_prev")
            btn_prev.callback = self._on_prev
            nav_buttons.append(btn_prev)
        if self.page < _TOTAL_PAGES:
            btn_next = Button(label="Page suivante ▶", style=ButtonStyle.secondary, custom_id="roles_next")
            btn_next.callback = self._on_next
            nav_buttons.append(btn_next)
        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="roles_back")
        btn_back.callback = self._on_back
        nav_buttons.append(btn_back)
        c.add_item(ActionRow(*nav_buttons))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    def _make_save(self, field: str):
        async def _save(interaction: Interaction, role_ids: list[int]) -> None:
            # Rôle donné automatiquement au rank (audit 2026-12) : il faut
            # « Gérer les rôles », un rôle sous le sien, et jamais Administrateur.
            refus = assignable_role_problem(interaction.user, interaction.guild.get_role(role_ids[0]))
            if refus is not None:
                return await interaction.response.send_message(
                    view=error_container(refus), ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
            self.cfg = await save_rank_config(self.server, **{field: role_ids[0]})
            await interaction.response.edit_message(
                view=_RolesView(
                    self.guild_id, self.server, self.cfg, self.owner_id,
                    page=self.page, dashboard=self.dashboard,
                )
            )
        return _save

    async def _on_prev(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=_RolesView(
                self.guild_id, self.server, cfg, self.owner_id,
                page=self.page - 1, dashboard=self.dashboard,
            )
        )

    async def _on_next(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=_RolesView(
                self.guild_id, self.server, cfg, self.owner_id,
                page=self.page + 1, dashboard=self.dashboard,
            )
        )

    async def _on_back(self, interaction: Interaction) -> None:
        cfg = await load_rank_config(self.server)
        await interaction.response.edit_message(
            view=ConfigRankView(self.guild_id, self.server, cfg, self.owner_id, dashboard=self.dashboard)
        )
