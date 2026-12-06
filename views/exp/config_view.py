"""
views/exp/config_view.py — Interface de configuration du système d'EXP.

  - Exclusions : salons / catégories et rôles sans gain d'EXP (fenêtre avec
    deux menus multi-sélection, 25 maximum chacun).
  - Salons d'annonce et de logs : le bot vérifie qu'il peut y voir et y écrire.
  - 📜 Salon des logs EXP (/exp gestion + configuration), distinct des logs
    de modération ; chaque modification de cette interface y est journalisée.
  - 🎨 Style de la carte /exp level (par serveur) : réservé Gold+ (sinon
    bouton « Gold+ » qui présente l'offre), avec aperçu. Sans Gold+, la carte
    utilise le style par défaut (Noël pour l'instant).
  - Discord limite un message à 40 composants : l'interface en utilise 37
    au maximum (cf. tests), d'où les gains message + vocal regroupés dans
    une seule fenêtre et les salons en « Choisir / Retirer ».
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Section, Separator, TextDisplay

from utils.boutique.gold_manager import is_gold, send_gold_error
from utils.container_universel import error_container
from utils.exp_image import CARD_STYLES, DEFAULT_STYLE, ExpImageBuilder, resolve_style
from utils.perm_admin import is_admin
from utils.managers.exp_log_manager import log_config_change
from utils.managers.exp_manager import (
    MAX_EXCLUDED_CHANNELS, MAX_EXCLUDED_ROLES, get_user_exp, load_exp_config, save_exp_config,
)
from utils.settings import settings

from views._components.base_view import BaseLayoutView
from views._components.select_page import SelectPageView
from views._components.text_modal import TextModal
from utils.system_colors import system_container

log = logging.getLogger(__name__)


# ============================================================
# 🔩 Paramètres
# ============================================================

MAX_EXP_PER_TICK = 1000
MAX_BOOST_PERCENT = 500
SHOWN_EXCLUSIONS = 8  # au-delà : « +N »
DEFAULT_STYLE_VALUE = "default"  # option « Par défaut » du menu de style (enregistré : NULL)
EMOJI_EDIT = "<:modifier:1495444144712192003>"
EMOJI_DEL = "<:supprimer:1495444051623809075>"
EXCLUDABLE_CHANNEL_TYPES = [
    discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.forum,
    discord.ChannelType.voice, discord.ChannelType.stage_voice, discord.ChannelType.category,
]


def _state_btn(active: bool) -> Button:
    """Bouton d'état ON/OFF."""
    return Button(
        label="Activé" if active else "Désactivé",
        style=ButtonStyle.success if active else ButtonStyle.danger,
        emoji="<:valider:1495444292867723284>" if active else "<:annuler:1495444256754761979>",
    )


def _role_label(role_id: Optional[int], guild: discord.Guild) -> str:
    """Affichage du rôle boost configuré."""
    if role_id is None:
        return "`Aucun`"
    role = guild.get_role(role_id)
    return role.mention if role is not None else f"`Rôle supprimé (ID {role_id})`"


def _channel_label(channel_id: Optional[int], guild: discord.Guild) -> str:
    """Affichage du salon d'annonce de level-up configuré."""
    if channel_id is None:
        return "`Non configuré`"
    channel = guild.get_channel(channel_id)
    return channel.mention if channel is not None else f"`Salon supprimé (ID {channel_id})`"


def _mentions(ids: list[int], resolve, kind: str) -> str:
    """Liste courte de mentions (« Aucun » si vide, « +N » au-delà de SHOWN_EXCLUSIONS)."""
    if not ids:
        return "`Aucun`"
    shown = []
    for i in ids[:SHOWN_EXCLUSIONS]:
        obj = resolve(i)
        shown.append(obj.mention if obj is not None else f"`{kind} supprimé`")
    extra = len(ids) - SHOWN_EXCLUSIONS
    return ", ".join(shown) + (f" +{extra}" if extra > 0 else "")


def bot_channel_problem(channel, me: Optional[discord.Member]) -> Optional[str]:
    """Permissions manquantes au bot pour annoncer dans ce salon (None si OK)."""
    if me is None:
        return None
    perms = channel.permissions_for(me)
    missing = []
    if not perms.view_channel:
        missing.append("Voir le salon")
    if isinstance(channel, discord.Thread):
        if not perms.send_messages_in_threads:
            missing.append("Envoyer des messages dans les fils")
    elif not perms.send_messages:
        missing.append("Envoyer des messages")
    if not missing:
        return None
    return f"Il me manque la permission {', '.join(f'**{m}**' for m in missing)} dans {channel.mention}."


# ============================================================
# 🧩 Construction de l'interface
# ============================================================

async def create_config_view(guild_id: int, bot, author_id: Optional[int] = None) -> Optional[BaseLayoutView]:
    """Construit l'interface de configuration du système d'EXP."""

    guild = bot.get_guild(guild_id)
    if guild is None:
        log.error("[EXP] Guild %s introuvable dans le cache", guild_id)
        return None

    cfg = await load_exp_config(guild_id)
    enabled = cfg.get("enabled", False)
    per_message = cfg.get("exp_per_message", 10)
    per_voice_minute = cfg.get("exp_per_voice_minute", 2)
    boost_role_id = cfg.get("boost_role_id")
    boost_percent = cfg.get("boost_percent", 0)
    levelup_announce_enabled = cfg.get("levelup_announce_enabled", False)
    levelup_channel_id = cfg.get("levelup_channel_id")
    log_channel_id = cfg.get("log_channel_id")
    excluded_channel_ids = list(cfg.get("excluded_channel_ids") or [])
    excluded_role_ids = list(cfg.get("excluded_role_ids") or [])

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = system_container("exp")

    container.add_item(TextDisplay("# 🧩 Configuration Expérience"))
    container.add_item(Separator())

    btn_sys = _state_btn(enabled)
    btn_sys.callback = _cb_toggle(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay("**🔘 Statut du système**\n-# Active ou désactive le gain d'EXP."),
        accessory=btn_sys,
    ))
    container.add_item(Separator())

    # ── Gains (message + vocal, une seule fenêtre) ────────────────────
    btn_gains = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_gains.callback = _cb_edit_gains(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**💬 Gains d'EXP**\n"
            f"-# Par message : **{per_message}** · Par minute en vocal : **{per_voice_minute}**"
        ),
        accessory=btn_gains,
    ))
    container.add_item(Separator())

    if boost_role_id is not None:
        role_btn = Button(label="Retirer", style=ButtonStyle.danger, emoji=EMOJI_DEL)
        role_btn.callback = _cb_clear_boost_role(guild_id, bot, author_id)
    else:
        role_btn = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
        role_btn.callback = _cb_pick_boost_role(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            f"**🚀 Rôle boost**\n-# Bonus de gain d'EXP (%).\n"
            f"-# Actuel : {_role_label(boost_role_id, guild)}"
        ),
        accessory=role_btn,
    ))

    btn_percent = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_percent.callback = _cb_edit_number(
        guild_id, bot, author_id, key="boost_percent", title="🚀 Bonus du rôle boost (%)", max_value=MAX_BOOST_PERCENT
    )
    container.add_item(Section(
        TextDisplay(f"**🚀 Bonus du rôle boost**\n-# Actuel : **{boost_percent}%**"),
        accessory=btn_percent,
    ))
    container.add_item(Separator())

    # ── Annonce de montée de niveau (2026-09) ────────────────────────
    # Option explicite + salon dédié, sans quoi rien n'est jamais annoncé
    # (cf. cogs/events/exp_listener.py::_notify_level_up).
    btn_announce = _state_btn(levelup_announce_enabled)
    btn_announce.callback = _cb_toggle_levelup_announce(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**🔔 Annonce de montée de niveau**\n"
            "-# Message permanent envoyé dans le salon ci-dessous à chaque level-up.\n"
            "-# Nécessite un salon configuré pour être activée."
        ),
        accessory=btn_announce,
    ))
    container.add_item(Section(
        TextDisplay(f"**📢 Salon d'annonce**\n-# Actuel : {_channel_label(levelup_channel_id, guild)}"),
        accessory=_channel_button(
            levelup_channel_id,
            pick=_cb_pick_levelup_channel(guild_id, bot, author_id),
            clear=_cb_clear_levelup_channel(guild_id, bot, author_id),
        ),
    ))

    # ── Logs EXP (distincts des logs de modération) ──────────────────
    container.add_item(Section(
        TextDisplay(
            "**📜 Salon des logs**\n-# Modifications d'EXP (/exp gestion) et de la configuration.\n"
            f"-# Actuel : {_channel_label(log_channel_id, guild)}"
        ),
        accessory=_channel_button(
            log_channel_id,
            pick=_cb_pick_log_channel(guild_id, bot, author_id),
            clear=_cb_clear_log_channel(guild_id, bot, author_id),
        ),
    ))
    container.add_item(Separator())

    # ── Exclusions ────────────────────────────────────────────────────
    btn_excl = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_excl.callback = _cb_edit_exclusions(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**🚫 Exclusions**\n-# Aucun gain d'EXP dans ces salons / catégories (fils compris) ni pour ces rôles.\n"
            f"-# Salons : {_mentions(excluded_channel_ids, guild.get_channel, 'Salon')}\n"
            f"-# Rôles : {_mentions(excluded_role_ids, guild.get_role, 'Rôle')}"
        ),
        accessory=btn_excl,
    ))
    container.add_item(Separator())

    doc_btn = Button(label="Documentation", style=ButtonStyle.link, url=settings.doc_url, emoji="📚")
    # ── Style de la carte (Gold+) ─────────────────────────────────────
    if is_gold(guild_id):
        style = resolve_style(cfg.get("card_style"), guild_id)
        btn_style = Button(label=f"Style carte : {style.label}", style=ButtonStyle.secondary, emoji="🎨")
        btn_style.callback = _cb_open_style(guild_id, bot, author_id)
    else:
        btn_style = Button(label="Style carte · Gold+", style=ButtonStyle.blurple, emoji="✨")
        btn_style.callback = _cb_style_gold_lock(author_id)
    container.add_item(ActionRow(doc_btn, btn_style))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


def _channel_button(channel_id: Optional[int], *, pick, clear) -> Button:
    """« Choisir » si aucun salon, sinon « Retirer » (même principe que le rôle boost)."""
    if channel_id is None:
        btn = Button(label="Choisir", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
        btn.callback = pick
    else:
        btn = Button(label="Retirer", style=ButtonStyle.danger, emoji=EMOJI_DEL)
        btn.callback = clear
    return btn


# ============================================================
# 📑 CallBack
# ============================================================

def _guard(author_id: Optional[int]):
    """Vérification auteur + administrateur."""

    async def check(interaction: Interaction) -> bool:
        if author_id is not None and interaction.user.id != author_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** de la commande peut utiliser ce __menu__."),
                ephemeral=True,
            )
            return False
        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur** pour effectuer cette **action**."),
                ephemeral=True,
            )
            return False
        return True
    return check


async def _rerender(interaction: Interaction, guild_id: int, bot, author_id):
    """Met à jour l'interface."""
    new_view = await create_config_view(guild_id, bot, author_id)
    if new_view is None:
        await interaction.response.send_message(
            view=error_container("Serveur **introuvable**."), ephemeral=True
        )
        return
    if interaction.response.is_done():
        await interaction.edit_original_response(view=new_view)
    else:
        await interaction.response.edit_message(view=new_view)


async def _logc(interaction: Interaction, change: str, *, cfg: Optional[dict] = None) -> None:
    """Journalise une modification de la configuration (salon des logs EXP). Ne lève jamais."""
    try:
        if interaction.guild is not None:
            await log_config_change(interaction.guild, interaction.user.id, change, cfg=cfg)
    except Exception:
        log.exception("[EXP] Log de configuration impossible")


def _cb_toggle(guild_id, bot, author_id):
    """Gère le bouton d'activation."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        current = (await load_exp_config(guild_id)).get("enabled", False)
        await save_exp_config(guild_id, {"enabled": not current})
        await _rerender(interaction, guild_id, bot, author_id)
        await _logc(interaction, f"**Statut** : {'activé' if not current else 'désactivé'}")
    return cb


def _cb_edit_number(guild_id, bot, author_id, *, key: str, title: str, max_value: int = MAX_EXP_PER_TICK):
    """Gère l'édition d'une valeur numérique de la config (EXP/message, EXP/min vocal, %boost)."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        current = (await load_exp_config(guild_id)).get(key, 0)

        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            if not value.isdigit():
                await inter.response.send_message(
                    view=error_container("La valeur doit être un **nombre entier**."), ephemeral=True
                )
                return
            n = int(value)
            if n < 0 or n > max_value:
                await inter.response.send_message(
                    view=error_container(f"La valeur doit être entre **0** et **{max_value}**."),
                    ephemeral=True,
                )
                return
            await save_exp_config(guild_id, {key: n})
            await _rerender(inter, guild_id, bot, author_id)
            await _logc(inter, f"**{CONFIG_LABELS.get(key, key)}** : {current} ➜ **{n}**")

        modal = TextModal(
            title=title,
            label="Valeur",
            placeholder=f"Ex : {current}",
            default=str(current),
            max_length=4,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


CONFIG_LABELS = {
    "exp_per_message": "EXP par message",
    "exp_per_voice_minute": "EXP par minute en vocal",
    "boost_percent": "Bonus du rôle boost (%)",
}


class GainsModal(discord.ui.Modal):
    """EXP par message + EXP par minute en vocal, dans une seule fenêtre."""

    def __init__(self, per_message: int, per_voice: int, on_done):
        super().__init__(title="💬 Gains d'EXP")
        self._on_done = on_done
        self.per_message = discord.ui.TextInput(label="EXP par message", default=str(per_message), max_length=4)
        self.per_voice = discord.ui.TextInput(label="EXP par minute en vocal", default=str(per_voice), max_length=4)
        self.add_item(self.per_message)
        self.add_item(self.per_voice)

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_done(interaction, self.per_message.value, self.per_voice.value)


def _cb_edit_gains(guild_id, bot, author_id):
    """Gère la fenêtre des gains (message + vocal)."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        cfg = await load_exp_config(guild_id)
        old = {k: cfg.get(k, 0) for k in ("exp_per_message", "exp_per_voice_minute")}

        async def on_done(inter: Interaction, per_message: str, per_voice: str):
            values = {}
            for key, raw in (("exp_per_message", per_message), ("exp_per_voice_minute", per_voice)):
                raw = (raw or "").strip()
                if not raw.isdigit() or int(raw) > MAX_EXP_PER_TICK:
                    await inter.response.send_message(view=error_container(
                        f"**{CONFIG_LABELS[key]}** : un nombre entier entre **0** et **{MAX_EXP_PER_TICK}**."
                    ), ephemeral=True)
                    return
                values[key] = int(raw)
            await save_exp_config(guild_id, values)
            await _rerender(inter, guild_id, bot, author_id)
            changes = [f"**{CONFIG_LABELS[k]}** : {old[k]} ➜ **{v}**" for k, v in values.items() if old[k] != v]
            if changes:
                await _logc(inter, "\n".join(changes))

        await interaction.response.send_modal(GainsModal(old["exp_per_message"], old["exp_per_voice_minute"], on_done))
    return cb


def _cb_clear_boost_role(guild_id, bot, author_id):
    """Gère le retrait du rôle boost."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_exp_config(guild_id, {"boost_role_id": None})
        await _rerender(interaction, guild_id, bot, author_id)
        await _logc(interaction, "**Rôle boost** : retiré")
    return cb


async def _validate_boost_role(interaction: Interaction, role_id: int) -> Optional[str]:
    """Vérification de sécurité pour le rôle boost."""
    guild = interaction.guild
    role = guild.get_role(role_id) if guild else None
    if role is None:
        return "Rôle introuvable sur ce serveur."
    if role.is_default():
        return "Le rôle **everyone** ne peut pas être utilisé."
    return None


def _cb_toggle_levelup_announce(guild_id, bot, author_id):
    """Gère l'activation/désactivation de l'annonce de level-up — refuse
    l'activation tant qu'aucun salon n'est configuré, pour ne pas laisser
    l'admin croire que l'option est active alors qu'elle ne fera rien
    (cf. _notify_level_up qui exige les deux : option + salon)."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        cfg = await load_exp_config(guild_id)
        current = cfg.get("levelup_announce_enabled", False)

        if not current and not cfg.get("levelup_channel_id"):
            await interaction.response.send_message(
                view=error_container(
                    "Choisis d'abord un **salon d'annonce** avant d'activer cette option."
                ),
                ephemeral=True,
            )
            return

        await save_exp_config(guild_id, {"levelup_announce_enabled": not current})
        await _rerender(interaction, guild_id, bot, author_id)
        await _logc(interaction, f"**Annonce de montée de niveau** : {'activée' if not current else 'désactivée'}")
    return cb


async def _validate_levelup_channel(interaction: Interaction, channel_id: int) -> Optional[str]:
    """Vérification de sécurité pour le salon d'annonce de level-up."""
    guild = interaction.guild
    channel = guild.get_channel(channel_id) if guild else None
    if channel is None:
        return "Salon introuvable sur ce serveur."
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return "Le salon choisi doit être un salon textuel."
    return bot_channel_problem(channel, guild.me)


def _cb_pick_levelup_channel(guild_id, bot, author_id):
    """Gère la sélection du salon d'annonce de level-up."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        cfg = await load_exp_config(guild_id)

        async def _on_save(channel_id: int) -> None:
            await save_exp_config(guild_id, {"levelup_channel_id": channel_id})
            await _logc(interaction, f"**Salon d'annonce** : <#{channel_id}>")

        async def _build_return_view():
            return await create_config_view(guild_id, bot, author_id)

        await interaction.response.edit_message(
            view=SelectPageView(
                kind="channel",
                title="📢 Salon d'annonce",
                description="-# Salon où seront envoyées les annonces de montée de niveau.",
                current_value=cfg.get("levelup_channel_id"),
                owner_id=author_id,
                on_save=_on_save,
                build_return_view=_build_return_view,
                validate=_validate_levelup_channel,
            )
        )
    return cb


def _cb_clear_levelup_channel(guild_id, bot, author_id):
    """Gère le retrait du salon d'annonce — désactive aussi l'option pour
    ne jamais laisser `levelup_announce_enabled=True` sans salon valide."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_exp_config(guild_id, {"levelup_channel_id": None, "levelup_announce_enabled": False})
        await _rerender(interaction, guild_id, bot, author_id)
        await _logc(interaction, "**Salon d'annonce** : retiré (annonce désactivée)")
    return cb


def _cb_pick_boost_role(guild_id, bot, author_id):
    """Gère la sélection du rôle boost."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        cfg = await load_exp_config(guild_id)

        async def _on_save(role_id: int) -> None:
            await save_exp_config(guild_id, {"boost_role_id": role_id})
            await _logc(interaction, f"**Rôle boost** : <@&{role_id}>")

        async def _build_return_view():
            return await create_config_view(guild_id, bot, author_id)

        await interaction.response.edit_message(
            view=SelectPageView(
                kind="role",
                title="🚀 Rôle boost",
                description="-# Rôle bénéficiant d'un boost d'exp.",
                current_value=cfg.get("boost_role_id"),
                owner_id=author_id,
                on_save=_on_save,
                build_return_view=_build_return_view,
                validate=_validate_boost_role,
            )
        )
    return cb


# ── Exclusions ─────────────────────────────────────────────────────

class ExclusionsModal(discord.ui.Modal):
    """Fenêtre de choix des salons / catégories et rôles exclus."""

    def __init__(self, channel_ids: list[int], role_ids: list[int], on_done):
        super().__init__(title="🚫 Exclusions EXP")
        self._on_done = on_done
        self.channels = discord.ui.ChannelSelect(
            channel_types=EXCLUDABLE_CHANNEL_TYPES, placeholder="Aucun salon exclu",
            min_values=0, max_values=MAX_EXCLUDED_CHANNELS, required=False,
            default_values=[discord.SelectDefaultValue(id=i, type=discord.SelectDefaultValueType.channel)
                            for i in channel_ids[:MAX_EXCLUDED_CHANNELS]],
        )
        self.roles = discord.ui.RoleSelect(
            placeholder="Aucun rôle exclu", min_values=0, max_values=MAX_EXCLUDED_ROLES, required=False,
            default_values=[discord.SelectDefaultValue(id=i, type=discord.SelectDefaultValueType.role)
                            for i in role_ids[:MAX_EXCLUDED_ROLES]],
        )
        self.add_item(discord.ui.Label(
            text="Salons / catégories exclus",
            description="Une catégorie exclut tous ses salons ; un salon exclut ses fils.",
            component=self.channels,
        ))
        self.add_item(discord.ui.Label(
            text="Rôles exclus", description="Les membres ayant un de ces rôles ne gagnent pas d'EXP.",
            component=self.roles,
        ))

    async def on_submit(self, interaction: Interaction) -> None:
        await self._on_done(interaction, [c.id for c in self.channels.values], [r.id for r in self.roles.values])


def _cb_edit_exclusions(guild_id, bot, author_id):
    """Gère la fenêtre des exclusions."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        cfg = await load_exp_config(guild_id)

        async def on_done(inter: Interaction, channel_ids: list[int], role_ids: list[int]):
            if not await check(inter):
                return
            # Dédoublonnage + plafond (Discord limite déjà les menus à 25).
            channel_ids = list(dict.fromkeys(channel_ids))[:MAX_EXCLUDED_CHANNELS]
            role_ids = [i for i in dict.fromkeys(role_ids) if i != guild_id][:MAX_EXCLUDED_ROLES]
            await save_exp_config(guild_id, {"excluded_channel_ids": channel_ids, "excluded_role_ids": role_ids})
            await _rerender(inter, guild_id, bot, author_id)
            await _logc(inter, (
                f"**Salons exclus** : {', '.join(f'<#{i}>' for i in channel_ids) or 'aucun'}\n"
                f"**Rôles exclus** : {', '.join(f'<@&{i}>' for i in role_ids) or 'aucun'}"
            ))

        await interaction.response.send_modal(ExclusionsModal(
            list(cfg.get("excluded_channel_ids") or []), list(cfg.get("excluded_role_ids") or []), on_done,
        ))
    return cb


# ── Salon des logs EXP ─────────────────────────────────────────────

def _cb_pick_log_channel(guild_id, bot, author_id):
    """Gère la sélection du salon des logs EXP."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def _on_save(channel_id: int) -> None:
            await save_exp_config(guild_id, {"log_channel_id": channel_id})
            await _logc(interaction, f"**Salon des logs** : <#{channel_id}>")

        async def _build_return_view():
            return await create_config_view(guild_id, bot, author_id)

        await interaction.response.edit_message(
            view=SelectPageView(
                kind="channel",
                title="📜 Salon des logs EXP",
                description="-# Modifications d'EXP (/exp gestion) et de la configuration. Distinct des logs de modération.",
                current_value=None,
                owner_id=author_id,
                on_save=_on_save,
                build_return_view=_build_return_view,
                validate=_validate_levelup_channel,
            )
        )
    return cb


def _cb_clear_log_channel(guild_id, bot, author_id):
    """Désactive les logs EXP (dernier message envoyé dans l'ancien salon)."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        old_cfg = await load_exp_config(guild_id)
        await save_exp_config(guild_id, {"log_channel_id": None})
        await _rerender(interaction, guild_id, bot, author_id)
        await _logc(interaction, "**Salon des logs** : désactivé", cfg=old_cfg)
    return cb


# ── Style de la carte (Gold+) ──────────────────────────────────────

def _cb_style_gold_lock(author_id: Optional[int]):
    """Serveur sans Gold+ : présente l'offre."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await send_gold_error(interaction)
    return cb


def _gold_guard(author_id: Optional[int]):
    """Auteur + administrateur + serveur Gold+."""
    check = _guard(author_id)

    async def gold_check(interaction: Interaction) -> bool:
        if not await check(interaction):
            return False
        if interaction.guild is None or not is_gold(interaction.guild.id):
            await send_gold_error(interaction)
            return False
        return True
    return gold_check


def _style_choice_label(chosen: Optional[str]) -> str:
    default = CARD_STYLES[DEFAULT_STYLE]
    if chosen in CARD_STYLES:
        s = CARD_STYLES[chosen]
        return f"{s.emoji} **{s.label}**"
    return f"✨ **Par défaut** (actuellement {default.emoji} {default.label})"


async def create_style_view(guild_id: int, bot, author_id: Optional[int]) -> BaseLayoutView:
    """Page de choix du style de la carte /exp level (Gold+)."""
    cfg = await load_exp_config(guild_id)
    chosen = cfg.get("card_style") if cfg.get("card_style") in CARD_STYLES else None
    default = CARD_STYLES[DEFAULT_STYLE]

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = system_container("exp")
    container.add_item(TextDisplay("# 🎨 Style de la carte `/exp level`"))
    container.add_item(Separator())
    container.add_item(TextDisplay(f"**Style du serveur** : {_style_choice_label(chosen)}"))
    lines = [f"{s.emoji} **{s.label}**\n-# {s.description}" for s in CARD_STYLES.values()]
    lines.append(f"✨ **Par défaut**\n-# Suit le style GuideOn du moment (actuellement : {default.label}).")
    container.add_item(TextDisplay("\n".join(lines)))
    container.add_item(Separator())

    options = [discord.SelectOption(label=s.label, value=s.key, emoji=s.emoji, description=s.description[:100],
                                    default=s.key == chosen)
               for s in CARD_STYLES.values()]
    options.append(discord.SelectOption(
        label="Par défaut", value=DEFAULT_STYLE_VALUE, emoji="✨",
        description=f"Style GuideOn du moment (actuellement : {default.label})"[:100], default=chosen is None,
    ))
    select = discord.ui.Select(placeholder="Choisir le style du serveur", options=options)
    select.callback = _cb_set_style(guild_id, bot, author_id, select)
    container.add_item(ActionRow(select))

    btn_preview = Button(label="Aperçu", style=ButtonStyle.primary, emoji="🖼️")
    btn_preview.callback = _cb_preview_style(guild_id, author_id)
    btn_back = Button(label="Retour", style=ButtonStyle.secondary, emoji="↩️")
    btn_back.callback = _cb_back(guild_id, bot, author_id)
    container.add_item(ActionRow(btn_preview, btn_back))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# ✨ Avantage Gold+ · GuideOn Studio"))
    view.add_item(container)
    return view


def _cb_open_style(guild_id, bot, author_id):
    check = _gold_guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.edit_message(view=await create_style_view(guild_id, bot, author_id))
    return cb


def _cb_set_style(guild_id, bot, author_id, select: discord.ui.Select):
    check = _gold_guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        key = select.values[0] if select.values else None
        if key != DEFAULT_STYLE_VALUE and key not in CARD_STYLES:
            await interaction.response.send_message(view=error_container("Style **inconnu**."), ephemeral=True)
            return
        stored = None if key == DEFAULT_STYLE_VALUE else key
        await save_exp_config(guild_id, {"card_style": stored})
        await interaction.response.edit_message(view=await create_style_view(guild_id, bot, author_id))
        await _logc(interaction, f"**Style de la carte** : {_style_choice_label(stored)}")
    return cb


def _cb_preview_style(guild_id, author_id):
    check = _gold_guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            cfg = await load_exp_config(guild_id)
            member = interaction.user
            style = resolve_style(cfg.get("card_style"), guild_id)
            buffer = await ExpImageBuilder(member, await get_user_exp(guild_id, member.id), style=style.key).build()
            await interaction.followup.send(file=discord.File(buffer, filename="apercu.png"), ephemeral=True)
        except Exception:
            log.exception("[EXP] Aperçu du style échoué (guild=%s)", guild_id)
            await interaction.followup.send(view=error_container("Impossible de générer l'**aperçu**."), ephemeral=True)
    return cb


def _cb_back(guild_id, bot, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _rerender(interaction, guild_id, bot, author_id)
    return cb


# ============================================================
# 🧩 Classe principale
# ============================================================

class ExpConfigView:
    @classmethod
    async def create(cls, guild_id: int, author_id: int, bot):
        view = await create_config_view(guild_id, bot, author_id)

        if view is None:
            return error_container("**Impossible** de charger la __configuration__ (serveur introuvable).")
        return view
