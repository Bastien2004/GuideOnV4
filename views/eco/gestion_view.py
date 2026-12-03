"""
views/eco/gestion_view.py — Interface de gestion du solde d'un membre (/eco gestion).
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Container, Separator, TextDisplay

from utils.container_universel import error_container
from utils.perm_admin import is_admin
from utils.managers.eco_log_manager import log_admin_change
from utils.managers.eco_manager import (
    MAX_GESTION_AMOUNT,
    EcoError,
    admin_add,
    admin_remove,
    get_balance,
    get_transaction_history,
    load_eco_config,
    money,
    parse_amount,
)

from views._components.base_view import BaseLayoutView

log = logging.getLogger(__name__)

HISTORY_PREVIEW_LIMIT = 3

_TYPE_LABELS = {
    "daily": ("Daily", "🎁"),
    "admin_add": ("Ajout admin", "<:plus:1495444111505752154>"),
    "admin_remove": ("Retrait admin", "<:moins:1508532114465882285>"),
    "member_left": ("Départ du serveur", "🚪"),
    "transfer_out": ("Don envoyé", "💸"),
    "transfer_in": ("Don reçu", "💰"),
}


# ============================================================
# 📑 Fonctions (UI)
# ============================================================

def _format_history_line(entry: dict, cfg: dict) -> str:
    label, emoji = _TYPE_LABELS.get(entry["type"], (entry["type"], "•"))
    amount = entry["amount"]
    sign = "+" if amount >= 0 else ""
    if entry["type"] == "transfer_out" and entry.get("counterparty_id"):
        actor = f" · à <@{entry['counterparty_id']}>"
    elif entry["type"] == "transfer_in" and entry.get("counterparty_id"):
        actor = f" · de <@{entry['counterparty_id']}>"
    else:
        actor = f" · par <@{entry['actor_id']}>" if entry.get("actor_id") else ""
    reason = ""
    if entry.get("reason") and entry["type"] != "member_left":
        reason = f" — {discord.utils.escape_markdown(entry['reason'])}"
    return f"-# {emoji} {label} : **{sign}{money(amount, cfg)}**{actor}{reason}"


# ============================================================
# 🧩 Construction de l'interface
# ============================================================

async def create_gestion_view(
    guild_id: int, target_id: int, bot, author_id: Optional[int] = None
) -> Optional[BaseLayoutView]:
    """Construction de l'interface de gestion du solde d'un membre."""

    guild = bot.get_guild(guild_id)
    if guild is None:
        log.error("[ECO] Guild %s introuvable dans le cache", guild_id)
        return None

    target = guild.get_member(target_id)
    target_display = target.mention if target else f"`utilisateur {target_id}`"

    cfg = await load_eco_config(guild_id)
    balance = await get_balance(guild_id, target_id)
    history = await get_transaction_history(guild_id, target_id, limit=HISTORY_PREVIEW_LIMIT)

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = Container()

    container.add_item(TextDisplay("# <:investment:1558435075698327562> Gestion Économie"))
    container.add_item(Separator())

    container.add_item(TextDisplay(
        f"### 📊 Solde {target_display} :\n"
        f"-# ⇝ Solde actuel : **{money(balance['balance'], cfg)}**"
    ))
    container.add_item(Separator())

    if history:
        container.add_item(TextDisplay(
            "### 🧾 __Dernières actions__ :\n" + "\n".join(_format_history_line(h, cfg) for h in history)
        ))
        container.add_item(Separator())

    btn_add = Button(label="Ajouter", style=ButtonStyle.success, emoji="<:plus:1495444111505752154>")
    btn_add.callback = _cb_modify(guild_id, target_id, bot, author_id, add=True)

    btn_remove = Button(
        label="Retirer", style=ButtonStyle.secondary, emoji="<:moins:1508532114465882285>",
        disabled=balance["balance"] <= 0,
    )
    btn_remove.callback = _cb_modify(guild_id, target_id, bot, author_id, add=False)

    container.add_item(ActionRow(btn_add, btn_remove))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


# ============================================================
# 📑 CallBack
# ============================================================

def _guard(author_id: Optional[int]):
    """Sécurisation des boutons (auteur + admin)."""
    async def check(interaction: Interaction) -> bool:
        if author_id is not None and interaction.user.id != author_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** de la commande peut utiliser ce __menu__."),
                ephemeral=True,
            )
            return False
        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur** pour effectuer cette action."),
                ephemeral=True,
            )
            return False
        return True
    return check


async def _rerender(interaction: Interaction, guild_id: int, target_id: int, bot, author_id):
    """Met à jour l'interface."""
    new_view = await create_gestion_view(guild_id, target_id, bot, author_id)
    if new_view is None:
        await interaction.response.send_message(
            view=error_container("Serveur **introuvable**."), ephemeral=True
        )
        return
    if interaction.response.is_done():
        await interaction.edit_original_response(view=new_view)
    else:
        await interaction.response.edit_message(view=new_view)


class EcoAmountReasonModal(discord.ui.Modal):
    """Saisie du montant (+ raison optionnelle) pour /eco gestion.

    Même convention que EditContainerModal/AddButtonModal (medialink) :
    plusieurs TextInput sur un seul discord.ui.Modal, pas besoin d'étendre
    le TextModal générique (1 seul champ) pour ce cas précis.
    """

    def __init__(self, *, title: str, on_submit_amount) -> None:
        super().__init__(title=title)
        self._on_submit_amount = on_submit_amount

        self.amount_input = discord.ui.TextInput(
            label="Montant",
            placeholder="Ex : 500 ou 1 500",
            min_length=1,
            max_length=16,
            required=True,
        )
        self.reason_input = discord.ui.TextInput(
            label="Raison (optionnelle)",
            placeholder="Ex : récompense event Halloween",
            style=discord.TextStyle.short,
            required=False,
            max_length=200,
        )
        self.add_item(self.amount_input)
        self.add_item(self.reason_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._on_submit_amount(interaction, self.amount_input.value, self.reason_input.value)


def _cb_modify(guild_id, target_id, bot, author_id, *, add: bool):
    """Gère les boutons d'ajout et de retrait d'argent."""

    check = _guard(author_id)
    action_label = "Ajouter" if add else "Retirer"

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def on_submit(inter: Interaction, raw_amount: str, raw_reason: str):
            try:
                n = parse_amount(raw_amount, maximum=MAX_GESTION_AMOUNT)
                reason = raw_reason.strip() or None
                if add:
                    result = await admin_add(guild_id, target_id, n, actor_id=inter.user.id, reason=reason)
                else:
                    # Si n > solde : seul le solde disponible est retiré (pas de dette).
                    # Si le solde est à 0 : EcoError, rien n'est écrit.
                    result = await admin_remove(guild_id, target_id, n, actor_id=inter.user.id, reason=reason)
            except EcoError as exc:
                await inter.response.send_message(view=error_container(str(exc)), ephemeral=True)
                return
            except Exception:
                log.exception("[ECO_GESTION] Modification du solde échouée (guild=%s, target=%s)", guild_id, target_id)
                await inter.response.send_message(
                    view=error_container("Impossible de **modifier** le solde. Réessaie plus tard."),
                    ephemeral=True,
                )
                return
            await _rerender(inter, guild_id, target_id, bot, author_id)
            if inter.guild is not None:
                await log_admin_change(inter.guild, result, actor_id=inter.user.id, reason=reason)

        modal = EcoAmountReasonModal(title=f"{action_label} de l'argent", on_submit_amount=on_submit)
        await interaction.response.send_modal(modal)
    return cb


# ============================================================
# 🧩 Class principale
# ============================================================

class EcoGestionView:

    @classmethod
    async def create(cls, guild_id: int, target_id: int, author_id: int, bot) -> BaseLayoutView:
        view = await create_gestion_view(guild_id, target_id, bot, author_id)

        if view is None:
            return error_container("**Impossible** de charger l'interface de __gestion__.")
        return view
