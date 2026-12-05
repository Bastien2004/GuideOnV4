"""
views/eco/config_view.py — Interface de configuration du système d'économie (/eco config).
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Container, Section, Separator, TextDisplay

from utils.container_universel import error_container
from utils.perm_admin import is_admin
from utils.log_embed import COLOR_CONFIG
from utils.managers.eco_log_manager import log_config_change, send_eco_log
from utils.managers.eco_manager import (
    MAX_DAILY_AMOUNT,
    EcoError,
    load_eco_config,
    money,
    normalize_currency_name,
    normalize_currency_symbol,
    parse_amount,
    save_eco_config,
)

from views._components.base_view import BaseLayoutView
from views._components.channel_select import ChannelSelect
from views._components.text_modal import TextModal

log = logging.getLogger(__name__)

EMOJI_EDIT = "<:modifier:1495444144712192003>"
EMOJI_SUPP = "<:supprimer:1495444051623809075>"


# ============================================================
# 📑 Fonctions (UI)
# ============================================================

def _state_btn(active: bool, on: str = "Visible", off: str = "Masqué") -> Button:
    """Gestion bouton d'état : affiche l'état ACTUEL (Visible / Masqué, Activé / Désactivé)."""
    return Button(
        label=on if active else off,
        style=ButtonStyle.success if active else ButtonStyle.danger,
        emoji="<:valider:1495444292867723284>" if active else "<:annuler:1495444256754761979>",
    )


# ============================================================
# 🧩 Construction de l'interface
# ============================================================

async def create_eco_config_view(guild_id: int, bot, author_id: Optional[int] = None) -> Optional[BaseLayoutView]:
    """Construit l'interface de configuration."""

    guild = bot.get_guild(guild_id)
    if guild is None:
        log.error("[ECO] Guild %s introuvable dans le cache", guild_id)
        return None

    cfg = await load_eco_config(guild_id)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = Container()

    container.add_item(TextDisplay("# <:param:1552374201489297479> Configuration Économie"))
    container.add_item(Separator())

    # 💱 Monnaie
    btn_currency = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_currency.callback = _cb_edit_currency(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            f"**💱 Monnaie** : {cfg['currency_name']}\n"
            f"-# ➥ Exemple : `1 250` ➜ **{money(1250, cfg)}**"
        ),
        accessory=btn_currency,
    ))
    container.add_item(Separator())

    # 🎁 Daily
    btn_daily = Button(label="Modifier", style=ButtonStyle.secondary, emoji=EMOJI_EDIT)
    btn_daily.callback = _cb_edit_daily_amount(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(f"**🎁 Montant du /eco daily** :\n-# ➥ **{money(cfg['daily_amount'], cfg)}**"),
        accessory=btn_daily,
    ))
    container.add_item(Separator())

    # 🏆 Classement
    btn_lb = _state_btn(cfg["leaderboard_enabled"])
    btn_lb.callback = _cb_toggle_leaderboard(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**🏆 Classement** :\n"
            "-# ➥ Autorise ou masque le /eco leaderboard."
        ),
        accessory=btn_lb,
    ))
    container.add_item(Separator())

    # 💸 Dons entre membres
    btn_pay = _state_btn(cfg.get("pay_enabled", True), on="Activés", off="Désactivés")
    btn_pay.callback = _cb_toggle_pay(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**💸 Dons entre membres** :\n"
            "-# ➥ Autorise ou bloque le /eco pay."
        ),
        accessory=btn_pay,
    ))
    container.add_item(Separator())

    # 📜 Salon des logs
    channel_id = cfg.get("log_channel_id")
    channel_display = f"<#{channel_id}>" if channel_id else "`Non configuré`"
    label = TextDisplay(
        f"**📜 Salon des logs** : {channel_display}\n"
        "-# ➥ Ajouts et retraits d'argent, dons, départs de membres, configuration."
    )
    if channel_id:
        btn_clear = Button(style=ButtonStyle.danger, emoji=EMOJI_SUPP)
        btn_clear.callback = _cb_clear_log_channel(guild_id, bot, author_id)
        container.add_item(Section(label, accessory=btn_clear))
    else:
        container.add_item(label)
    select = ChannelSelect(
        placeholder="Choisir le salon des logs économie",
        on_select=_cb_select_log_channel(guild_id, bot, author_id),
    )
    container.add_item(ActionRow(select))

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
    new_view = await create_eco_config_view(guild_id, bot, author_id)
    if new_view is None:
        await interaction.response.send_message(
            view=error_container("Serveur **introuvable**."), ephemeral=True
        )
        return
    if interaction.response.is_done():
        await interaction.edit_original_response(view=new_view)
    else:
        await interaction.response.edit_message(view=new_view)


async def _reply_error(interaction: Interaction, message: str) -> None:
    await interaction.response.send_message(view=error_container(message), ephemeral=True)


def _cb_toggle_leaderboard(guild_id, bot, author_id):
    """Gère le bouton d'activation du leaderboard."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        current = (await load_eco_config(guild_id)).get("leaderboard_enabled", True)
        await save_eco_config(guild_id, {"leaderboard_enabled": not current})
        await _rerender(interaction, guild_id, bot, author_id)
        await log_config_change(
            interaction.guild, interaction.user.id,
            f"**Classement** : {'masqué' if current else 'visible'}",
        )
    return cb


def _cb_toggle_pay(guild_id, bot, author_id):
    """Active / désactive les dons entre membres (/eco pay)."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        current = (await load_eco_config(guild_id)).get("pay_enabled", True)
        await save_eco_config(guild_id, {"pay_enabled": not current})
        await _rerender(interaction, guild_id, bot, author_id)
        await log_config_change(
            interaction.guild, interaction.user.id,
            f"**Dons entre membres** : {'désactivés' if current else 'activés'}",
        )
    return cb


def _cb_edit_daily_amount(guild_id, bot, author_id):
    """Gère le bouton d'édition du montant du /eco daily."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        cfg = await load_eco_config(guild_id)

        async def on_submit(inter: Interaction, value: str):
            try:
                n = parse_amount(value, maximum=MAX_DAILY_AMOUNT)
            except EcoError as exc:
                await _reply_error(inter, str(exc))
                return
            new_cfg = await save_eco_config(guild_id, {"daily_amount": n})
            await _rerender(inter, guild_id, bot, author_id)
            await log_config_change(
                inter.guild, inter.user.id,
                f"**Montant du daily** : {money(cfg['daily_amount'], new_cfg)} ➜ **{money(n, new_cfg)}**",
            )

        modal = TextModal(
            title="🎁 Montant du /eco daily",
            label=f"Montant ({cfg['currency_name']})"[:45],
            placeholder="Ex : 200",
            default=str(cfg["daily_amount"]),
            min_length=1,
            max_length=12,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


class EcoCurrencyModal(discord.ui.Modal):
    """Saisie du nom et du symbole de la monnaie."""

    def __init__(self, *, cfg: dict, on_submit_currency) -> None:
        super().__init__(title="💱 Monnaie du serveur")
        self._on_submit_currency = on_submit_currency

        self.name_input = discord.ui.TextInput(
            label="Nom de la monnaie",
            placeholder="Ex : GuideCoins",
            default=cfg.get("currency_name"),
            min_length=1,
            max_length=32,
        )
        self.symbol_input = discord.ui.TextInput(
            label="Symbole ou emoji (après les montants)",
            placeholder="Ex : 🪙, $, pts, ou le nom d'un emoji du serveur",
            default=cfg.get("currency_symbol"),
            min_length=1,
            max_length=64,
        )
        self.add_item(self.name_input)
        self.add_item(self.symbol_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._on_submit_currency(interaction, self.name_input.value, self.symbol_input.value)


def _cb_edit_currency(guild_id, bot, author_id):
    """Gère le bouton de modification de la monnaie (nom + symbole)."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        cfg = await load_eco_config(guild_id)

        async def on_submit(inter: Interaction, raw_name: str, raw_symbol: str):
            try:
                name = normalize_currency_name(raw_name)
                symbol = normalize_currency_symbol(
                    raw_symbol,
                    guild_emojis=inter.guild.emojis if inter.guild else (),
                    get_emoji=bot.get_emoji,
                )
            except EcoError as exc:
                await _reply_error(inter, str(exc))
                return
            new_cfg = await save_eco_config(guild_id, {"currency_name": name, "currency_symbol": symbol})
            await _rerender(inter, guild_id, bot, author_id)
            await log_config_change(
                inter.guild, inter.user.id,
                f"**Monnaie** : {cfg['currency_name']} ({cfg['currency_symbol']}) ➜ "
                f"**{new_cfg['currency_name']}** ({new_cfg['currency_symbol']})",
            )

        await interaction.response.send_modal(EcoCurrencyModal(cfg=cfg, on_submit_currency=on_submit))
    return cb


def _cb_select_log_channel(guild_id, bot, author_id):
    """Choix du salon des logs économie."""
    check = _guard(author_id)
    async def cb(interaction: Interaction, channel_id: int):
        if not await check(interaction):
            return
        guild = interaction.guild
        channel = guild.get_channel(channel_id) if guild else None
        if channel is None:
            await _reply_error(interaction, "Salon **introuvable**.")
            return
        if guild.me is not None:
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages):
                await _reply_error(interaction, f"Je n'ai pas la permission d'écrire dans {channel.mention}.")
                return
        await save_eco_config(guild_id, {"log_channel_id": channel_id})
        await _rerender(interaction, guild_id, bot, author_id)
        await log_config_change(guild, interaction.user.id, f"**Salon des logs** : {channel.mention}")
    return cb


def _cb_clear_log_channel(guild_id, bot, author_id):
    """Désactive les logs économie."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        old_cfg = await load_eco_config(guild_id)
        await save_eco_config(guild_id, {"log_channel_id": None})
        await _rerender(interaction, guild_id, bot, author_id)
        # Dernier message dans l'ancien salon (envoyé avec l'ancienne config).
        await send_eco_log(
            interaction.guild, "⚙️ Configuration modifiée",
            [f"**Par** : <@{interaction.user.id}>", "**Salon des logs** : désactivé"],
            cfg=old_cfg, color=COLOR_CONFIG,
        )
    return cb


# ============================================================
# 🧩 Class principale
# ============================================================

class EcoConfigView:
    @classmethod
    async def create(cls, guild_id: int, author_id: int, bot):
        view = await create_eco_config_view(guild_id, bot, author_id)

        if view is None:
            return error_container("**Impossible** de charger la __configuration__ (serveur introuvable).")
        return view
