"""
views/exp/info_view.py — Interface explicatif du système d'EXP.
"""

from __future__ import annotations

import discord
from discord import ButtonStyle, SelectOption
from discord.ui import ActionRow, Button, Container, Select, Separator, TextDisplay

from utils.managers.exp_manager import LEVEL_TIERS, MAX_LEVEL
from utils.settings import settings
from views._components.base_view import BaseLayoutView
from utils.system_colors import system_container


# ============================================================
# 🔩 Paramètres
# ============================================================

EMOJI_BACK = "<:retour:1515658955190308995>"

_SECTION_OPTIONS = [
    SelectOption(label="Les gains", value="gains", emoji="💰", description="Comment gagner de l'EXP"),
    SelectOption(label="Les paliers", value="paliers", emoji="📈", description="Les rangs et niveaux"),
    SelectOption(label="Les commandes", value="commandes", emoji="📋", description="Toutes les commandes /exp"),
]

_COMMANDS = [
    ("`/exp level [membre]`", "Affiche le niveau et l'exp d'un membre."),
    ("`/exp leaderboard`", "Affiche le classement EXP du serveur."),
    ("`/exp info`", "Affiche le menu explicatif du système."),
    ("`/exp gestion <membre>`", "**Admin** — Ajuste manuellement l'EXP d'un membre."),
    ("`/exp config`", "**Admin** — Configure le système d'expérience."),
]


def _boost_role_label(role_id: int | None, guild: discord.Guild) -> str:
    if role_id is None:
        return "`Aucun rôle boost configuré sur ce serveur.`"
    role = guild.get_role(role_id)
    return role.mention if role is not None else "`Rôle supprimé`"


# ============================================================
# 🚧 Construction de la view
# ============================================================

class ExpInfoView(BaseLayoutView):
    """Menu explicatif de /exp info — écran d'accueil + 3 sections."""

    def __init__(self, *, guild: discord.Guild, cfg: dict, owner_id: int | None = None):
        super().__init__(owner_id=owner_id, timeout=300)
        self.guild = guild
        self.cfg = cfg
        self.section = "home"
        self._build()

    @classmethod
    async def create(cls, *, guild: discord.Guild, cfg: dict, owner_id: int | None = None) -> "ExpInfoView":
        return cls(guild=guild, cfg=cfg, owner_id=owner_id)


    def _build(self) -> None:
        self.clear_items()
        builders = {"gains": self._build_gains, "paliers": self._build_paliers, "commandes": self._build_commandes}
        container = builders.get(self.section, self._build_home)()
        self.add_item(container)

    def _footer(self, container: Container) -> None:
        container.add_item(Separator())
        container.add_item(TextDisplay("-# GuideOn Studio"))

    def _back_button(self) -> Button:
        btn = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
        btn.callback = self._cb_back
        return btn

    def _build_home(self) -> Container:
        container = system_container("exp")
        container.add_item(TextDisplay("# <:analyser:1495446292963528798> Système d'expérience"))
        container.add_item(Separator())

        container.add_item(TextDisplay(
            f"Ce système propose une progression dynamique de **{MAX_LEVEL} niveaux**, \n"
            f"répartis en **{len(LEVEL_TIERS)} paliers**. Tous personnalisés et propres à GuideOn.\n"
        ))
        if not self.cfg.get("enabled", False):
            container.add_item(TextDisplay("-# ⚠️ Le gain d'EXP est actuellement **désactivé** sur ce serveur."))
        container.add_item(Separator())

        container.add_item(TextDisplay("### <:lister:1495445288364675192> En savoir plus :"))

        select = Select(placeholder="📖 Choisir une section", options=_SECTION_OPTIONS)
        select.callback = self._cb_select_section
        container.add_item(ActionRow(select))
        container.add_item(Separator())

        doc_btn = Button(label="Documentation", style=ButtonStyle.link, url=settings.doc_url, emoji="📚")
        container.add_item(ActionRow(doc_btn))
        self._footer(container)
        return container

    def _build_gains(self) -> Container:
        container = system_container("exp")
        container.add_item(TextDisplay("# <:Up:1547703175061180607> Les gains d'exp"))
        container.add_item(Separator())

        per_message = self.cfg.get("exp_per_message", 10)
        per_voice = self.cfg.get("exp_per_voice_minute", 2)
        boost_role_id = self.cfg.get("boost_role_id")
        boost_percent = self.cfg.get("boost_percent", 0)

        txt_boost =  ""
        if boost_role_id and boost_percent > 0:
            txt_boost = f"-# {_boost_role_label(boost_role_id, self.guild)} bénéficie de **+{boost_percent}%** d'EXP."
        else:
            txt_boost = "`Aucun rôle boost configuré sur ce serveur.`"

        container.add_item(TextDisplay(
            "➥ **💬 Message** :\n"
            f"-# `+{per_message} EXP` par minute passée à envoyer des messages.\n\n"
        ))
        container.add_item(Separator())

        container.add_item(TextDisplay(
            "➥ **🎙️ Vocal** :\n"
            f"-# `+{per_voice} EXP` par minute passée dans un salon vocal. \n\n"
        ))
        container.add_item(Separator())

        container.add_item(TextDisplay(
            "➥ **✨ Rôle boost** :\n"
            f"{txt_boost}"
        ))
        if self.cfg.get("excluded_channel_ids") or self.cfg.get("excluded_role_ids"):
            container.add_item(TextDisplay("-# 🚫 Certains salons ou rôles ne rapportent pas d'EXP sur ce serveur."))
        container.add_item(Separator())

        container.add_item(ActionRow(self._back_button()))
        self._footer(container)
        return container


    def _build_paliers(self) -> Container:
        container = system_container("exp")
        container.add_item(TextDisplay("# <:AI:1547703102273093633> Les paliers"))
        container.add_item(Separator())

        tier_lines = [
            f"➤ **{tier['name']}** — Niveaux `{tier['range'][0]}` à `{tier['range'][1]}`."
            for tier in LEVEL_TIERS
        ]
        container.add_item(TextDisplay("\n".join(tier_lines)))
        container.add_item(Separator())

        container.add_item(ActionRow(self._back_button()))
        self._footer(container)
        return container

    def _build_commandes(self) -> Container:
        container = system_container("exp")
        container.add_item(TextDisplay("# <:programme:1539608621833527418> Les commandes"))
        container.add_item(Separator())

        lines = [f"➤ {cmd}\n-# {desc}" for cmd, desc in _COMMANDS]

        container.add_item(TextDisplay("\n".join(lines)))
        container.add_item(Separator())

        container.add_item(ActionRow(self._back_button()))
        self._footer(container)
        return container

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------

    async def _cb_select_section(self, interaction: discord.Interaction) -> None:
        self.section = interaction.data["values"][0]
        self._build()
        await self.push_update(interaction)

    async def _cb_back(self, interaction: discord.Interaction) -> None:
        self.section = "home"
        self._build()
        await self.push_update(interaction)