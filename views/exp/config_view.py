"""
views/exp/config_view.py — Interface de configuration du système d'EXP.

  - Exclusions : salons / catégories et rôles sans gain d'EXP (fenêtre avec
    deux menus multi-sélection, 25 maximum chacun).
  - Salon d'annonce : le bot vérifie qu'il peut y voir et y écrire.
  - 🎨 Style de la carte /exp level (par serveur) : section visible et
    utilisable uniquement par les développeurs pour le moment, avec aperçu.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Container, Section, Separator, TextDisplay

from utils.container_universel import error_container
from utils.exp_image import CARD_STYLES, ExpImageBuilder, get_style
from utils.perm_admin import is_admin
from utils.perm_dev import is_dev_user
from utils.managers.exp_manager import (
    MAX_EXCLUDED_CHANNELS, MAX_EXCLUDED_ROLES, get_user_exp, load_exp_config, save_exp_config,
)
from utils.settings import settings

from views._components.base_view import BaseLayoutView
from views._components.select_page import SelectPageView
from views._components.text_modal import TextModal

log = logging.getLogger(__name__)


# ============================================================
# 🔩 Paramètres
# ============================================================

MAX_EXP_PER_TICK = 1000
MAX_BOOST_PERCENT = 500
SHOWN_EXCLUSIONS = 8  # au-delà : « +N »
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
    excluded_channel_ids = list(cfg.get("excluded_channel_ids") or [])
    excluded_role_ids = list(cfg.get("excluded_role_ids") or [])
    show_style = author_id is not None and await is_dev_user(author_id)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = Container()

    container.add_item(TextDisplay("# 🧩 Configuration Expérience"))
    container.add_item(Separator())

    btn_sys = _state_btn(enabled)
    btn_sys.callback = _cb_toggle(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay("**🔘 Statut du système**\n-# Active ou désactive le gain d'EXP."),
        accessory=btn_sys,
    ))
    container.add_item(Separator())

    btn_per_message = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
    btn_per_message.callback = _cb_edit_number(guild_id, bot, author_id, key="exp_per_message", title="💬 EXP par message")
    container.add_item(Section(
        TextDisplay(f"**💬 EXP par message**\n-# Actuel : **{per_message}**"),
        accessory=btn_per_message,
    ))

    btn_per_voice = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
    btn_per_voice.callback = _cb_edit_number(guild_id, bot, author_id, key="exp_per_voice_minute", title="🎙️ EXP par minute en vocal")
    container.add_item(Section(
        TextDisplay(f"**🎙️ EXP par minute en vocal**\n-# Actuel : **{per_voice_minute}**"),
        accessory=btn_per_voice,
    ))
    container.add_item(Separator())

    if boost_role_id is not None:
        role_btn = Button(label="Retirer", style=ButtonStyle.danger, emoji="<:supprimer:1495444051623809075>")
        role_btn.callback = _cb_clear_boost_role(guild_id, bot, author_id)
    else:
        role_btn = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
        role_btn.callback = _cb_pick_boost_role(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            f"**🚀 Rôle boost**\n-# Bonus de gain d'EXP (%).\n"
            f"-# Actuel : {_role_label(boost_role_id, guild)}"
        ),
        accessory=role_btn,
    ))

    btn_percent = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
    btn_percent.callback = _cb_edit_number(
        guild_id, bot, author_id, key="boost_percent", title="🚀 Bonus du rôle boost (%)", max_value=MAX_BOOST_PERCENT
    )
    container.add_item(Section(
        TextDisplay(f"**🚀 Bonus du rôle boost**\n-# Actuel : **{boost_percent}%**"),
        accessory=btn_percent,
    ))
    container.add_item(Separator())

    # ── Annonce de montée de niveau (2026-09) ────────────────────────
    # Remplace l'ancien message éphémère de 8s dans le salon d'origine :
    # option explicite + salon dédié, sans quoi rien n'est jamais annoncé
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

    channel_btn_label = "Modifier" if levelup_channel_id is not None else "Choisir"
    channel_btn = Button(label=channel_btn_label, style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
    channel_btn.callback = _cb_pick_levelup_channel(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(f"**📢 Salon d'annonce**\n-# Actuel : {_channel_label(levelup_channel_id, guild)}"),
        accessory=channel_btn,
    ))
    if levelup_channel_id is not None:
        clear_channel_btn = Button(label="Retirer le salon", style=ButtonStyle.danger, emoji="<:supprimer:1495444051623809075>")
        clear_channel_btn.callback = _cb_clear_levelup_channel(guild_id, bot, author_id)
        container.add_item(ActionRow(clear_channel_btn))
    container.add_item(Separator())

    # ── Exclusions ────────────────────────────────────────────────────
    btn_excl = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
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
    bottom = ActionRow(doc_btn)
    # ── Style de la carte (développeurs uniquement pour le moment) ───
    # Bouton à côté de « Documentation » : l'interface reste sous la limite
    # Discord de 40 composants (cf. tests : 39 au maximum).
    if show_style:
        style = get_style(cfg.get("card_style"))
        btn_style = Button(label=f"Style carte : {style.label}", style=ButtonStyle.secondary, emoji="🎨")
        btn_style.callback = _cb_open_style(guild_id, bot, author_id)
        bottom.add_item(btn_style)
    container.add_item(bottom)
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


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


def _cb_toggle(guild_id, bot, author_id):
    """Gère le bouton d'activation."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        current = (await load_exp_config(guild_id)).get("enabled", False)
        await save_exp_config(guild_id, {"enabled": not current})
        await _rerender(interaction, guild_id, bot, author_id)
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


def _cb_clear_boost_role(guild_id, bot, author_id):
    """Gère le retrait du rôle boost."""
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_exp_config(guild_id, {"boost_role_id": None})
        await _rerender(interaction, guild_id, bot, author_id)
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

        await interaction.response.send_modal(ExclusionsModal(
            list(cfg.get("excluded_channel_ids") or []), list(cfg.get("excluded_role_ids") or []), on_done,
        ))
    return cb


# ── Style de la carte (développeurs) ───────────────────────────────

def _dev_guard(author_id: Optional[int]):
    """Auteur + administrateur + développeur."""
    check = _guard(author_id)

    async def dev_check(interaction: Interaction) -> bool:
        if not await check(interaction):
            return False
        if not await is_dev_user(interaction.user.id):
            await interaction.response.send_message(
                view=error_container("Le choix du style est **réservé aux développeurs** pour le moment."),
                ephemeral=True,
            )
            return False
        return True
    return dev_check


async def create_style_view(guild_id: int, bot, author_id: Optional[int]) -> BaseLayoutView:
    """Page de choix du style de la carte /exp level."""
    cfg = await load_exp_config(guild_id)
    current = get_style(cfg.get("card_style"))

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = Container()
    container.add_item(TextDisplay("# 🎨 Style de la carte `/exp level`"))
    container.add_item(Separator())
    lines = [
        f"{s.emoji} **{s.label}**{' · ✅ actuel' if s.key == current.key else ''}\n-# {s.description}"
        for s in CARD_STYLES.values()
    ]
    container.add_item(TextDisplay("\n".join(lines)))
    container.add_item(Separator())

    select = discord.ui.Select(
        placeholder="Choisir le style du serveur",
        options=[discord.SelectOption(label=s.label, value=s.key, emoji=s.emoji, description=s.description[:100],
                                      default=s.key == current.key)
                 for s in CARD_STYLES.values()],
    )
    select.callback = _cb_set_style(guild_id, bot, author_id, select)
    container.add_item(ActionRow(select))

    btn_preview = Button(label="Aperçu", style=ButtonStyle.primary, emoji="🖼️")
    btn_preview.callback = _cb_preview_style(guild_id, author_id)
    btn_back = Button(label="Retour", style=ButtonStyle.secondary, emoji="↩️")
    btn_back.callback = _cb_back(guild_id, bot, author_id)
    container.add_item(ActionRow(btn_preview, btn_back))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# 🛠️ Réservé aux développeurs pour le moment · GuideOn Studio"))
    view.add_item(container)
    return view


def _cb_open_style(guild_id, bot, author_id):
    check = _dev_guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.edit_message(view=await create_style_view(guild_id, bot, author_id))
    return cb


def _cb_set_style(guild_id, bot, author_id, select: discord.ui.Select):
    check = _dev_guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        key = select.values[0] if select.values else None
        if key not in CARD_STYLES:
            await interaction.response.send_message(view=error_container("Style **inconnu**."), ephemeral=True)
            return
        await save_exp_config(guild_id, {"card_style": key})
        log.info("[EXP] Style de carte -> %s (guild=%s, par=%s)", key, guild_id, interaction.user.id)
        await interaction.response.edit_message(view=await create_style_view(guild_id, bot, author_id))
    return cb


def _cb_preview_style(guild_id, author_id):
    check = _dev_guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            cfg = await load_exp_config(guild_id)
            member = interaction.user
            buffer = await ExpImageBuilder(member, await get_user_exp(guild_id, member.id),
                                           style=cfg.get("card_style")).build()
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
