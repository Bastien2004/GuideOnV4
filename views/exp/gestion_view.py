"""
views/exp/gestion_view.py — Interface de gestion de l'EXP d'un membre.

  - Ajout / retrait / réinitialisation journalisés dans le salon des logs
    EXP (/exp config), pas dans les logs de modération (EXP et niveau
    avant → après, cf. utils/managers/exp_log_manager.py).
  - La réinitialisation demande confirmation DANS l'interface (avant : un
    second message éphémère, et c'est lui qui était modifié au lieu de
    l'interface de gestion, qui gardait l'ancienne EXP).
"""

from __future__ import annotations

import logging
from typing import Optional

from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Separator, TextDisplay

from utils.container_universel import error_container
from utils.perm_admin import is_admin
from utils.managers.exp_log_manager import log_admin_change
from utils.managers.exp_manager import (
    add_exp, get_user_exp, level_progress, remove_exp, reset_exp, text_progress_bar,
)

from views._components.base_view import BaseLayoutView
from views._components.text_modal import TextModal
from utils.system_colors import system_container

log = logging.getLogger(__name__)


# ============================================================
# 🔩 Paramètres
# ============================================================

MIN_EXP_EDIT = 1
MAX_EXP_EDIT = 1_000_000


# ============================================================
# 🧩 Construction de l'interface
# ============================================================

async def create_gestion_view(guild_id: int, target_id: int, bot, author_id: Optional[int] = None) -> Optional[BaseLayoutView]:
    """Construit l'interface de gestion de l'EXP d'un membre."""

    guild = bot.get_guild(guild_id)
    if guild is None:
        log.error("[EXP] Guild %s introuvable dans le cache", guild_id)
        return None

    target = guild.get_member(target_id)
    target_display = target.mention if target else f"`utilisateur {target_id}`"

    total_exp = await get_user_exp(guild_id, target_id)
    stats = level_progress(total_exp)
    bar = text_progress_bar(stats["progress_ratio"])

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = system_container("exp")

    container.add_item(TextDisplay("# 🧩 Gestion Expérience"))
    container.add_item(Separator())

    container.add_item(TextDisplay(
        f"👤 **Membre :** {target_display}\n"
        f"🏅 **Niveau :** {stats['level']} ({stats['tier']})\n"
        f"✨ **EXP :** {stats['current_exp']} / {stats['next_level_exp']}\n"
        f"{bar}"
    ))
    container.add_item(Separator())

    btn_add = Button(label="Ajouter", style=ButtonStyle.success, emoji="<:plus:1495444111505752154>")
    btn_add.callback = _cb_modify(guild_id, target_id, bot, author_id, add=True)

    btn_remove = Button(label="Retirer", style=ButtonStyle.secondary, emoji="<:moins:1508532114465882285>")
    btn_remove.callback = _cb_modify(guild_id, target_id, bot, author_id, add=False)

    btn_reset = Button(label="Réinitialiser", style=ButtonStyle.danger, emoji="<:recharger:1495444327629852703>")
    btn_reset.callback = _cb_reset(guild_id, target_id, bot, author_id)

    container.add_item(ActionRow(btn_add, btn_remove, btn_reset))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


# ============================================================
# 📑 CallBacks
# ============================================================

def _guard(author_id: Optional[int]):
    """Vérification de l'interaction (auteur de la commande + admin)."""

    async def check(interaction: Interaction) -> bool:
        if author_id is not None and interaction.user.id != author_id:
            await interaction.response.send_message(
                view=error_container("Seul l'**auteur** de la commande peut utiliser ce __menu__."),
                ephemeral=True,
            )
            return False

        if not is_admin(interaction):
            await interaction.response.send_message(
                view=error_container("Vous devez être **Administrateur** pour réaliser cette action."),
                ephemeral=True,
            )
            return False
        return True
    return check


async def _rerender(interaction: Interaction, guild_id: int, target_id: int, bot, author_id):
    """Met à jour l'interface après une mutation."""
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


def _cb_modify(guild_id, target_id, bot, author_id, *, add: bool):
    """Gère les boutons d'ajout et de retrait d'EXP."""

    check = _guard(author_id)
    action_label = "Ajouter" if add else "Retirer"

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            if not value.isdigit():
                await inter.response.send_message(
                    view=error_container("La __quantité__ doit être un **nombre entier positif**."),
                    ephemeral=True,
                )
                return

            amount = int(value)
            if amount < MIN_EXP_EDIT or amount > MAX_EXP_EDIT:
                await inter.response.send_message(
                    view=error_container(
                        f"La quantité doit être entre **{MIN_EXP_EDIT}** et **{MAX_EXP_EDIT:,}**."
                    ),
                    ephemeral=True,
                )
                return

            before = await get_user_exp(guild_id, target_id)
            if add:
                result = await add_exp(guild_id, target_id, amount)
            else:
                result = await remove_exp(guild_id, target_id, amount)
            await _rerender(inter, guild_id, target_id, bot, author_id)
            await _log(inter.guild, inter.user.id, target_id, "add" if add else "remove", before, result.total_exp)

        modal = TextModal(
            title=f"{action_label} de l'EXP",
            label="Quantité d'EXP",
            placeholder=f"Entre {MIN_EXP_EDIT} et {MAX_EXP_EDIT:,}",
            max_length=7,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


async def _log(guild, moderator_id: int, target_id: int, action: str, before: int, after: int) -> None:
    """Journalise une modification manuelle d'EXP (salon des logs EXP, si configuré)."""
    if guild is None:
        return
    try:
        await log_admin_change(guild, actor_id=moderator_id, target_id=target_id, action=action,
                               before=before, after=after)
    except Exception:
        log.exception("[EXP] Journalisation de l'ajustement échouée (guild=%s)", guild.id)


def create_reset_confirm_view(guild_id, target_id, bot, author_id) -> BaseLayoutView:
    """Demande de confirmation affichée à la place de l'interface de gestion."""
    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = system_container("exp")
    container.add_item(TextDisplay("# ⚠️ Réinitialiser l'EXP"))
    container.add_item(Separator())
    container.add_item(TextDisplay(f"Remettre l'**EXP** de <@{target_id}> à **zéro** ?\n-# Action irréversible."))
    btn_ok = Button(label="Réinitialiser", style=ButtonStyle.danger, emoji="<:recharger:1495444327629852703>")
    btn_ok.callback = _cb_reset_confirm(guild_id, target_id, bot, author_id)
    btn_no = Button(label="Annuler", style=ButtonStyle.secondary)
    btn_no.callback = _cb_back(guild_id, target_id, bot, author_id)
    container.add_item(ActionRow(btn_ok, btn_no))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))
    view.add_item(container)
    return view


def _cb_reset(guild_id, target_id, bot, author_id):
    """Gère le bouton de reset de l'EXP (affiche la confirmation)."""

    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await interaction.response.edit_message(view=create_reset_confirm_view(guild_id, target_id, bot, author_id))
    return cb


def _cb_reset_confirm(guild_id, target_id, bot, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        before = await get_user_exp(guild_id, target_id)
        await reset_exp(guild_id, target_id)
        await _rerender(interaction, guild_id, target_id, bot, author_id)
        await _log(interaction.guild, interaction.user.id, target_id, "reset", before, 0)
    return cb


def _cb_back(guild_id, target_id, bot, author_id):
    check = _guard(author_id)

    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await _rerender(interaction, guild_id, target_id, bot, author_id)
    return cb


# ============================================================
# 🧩 Classe principale
# ============================================================

class ExpGestionView:

    @classmethod
    async def create(cls, guild_id: int, target_id: int, author_id: int, bot) -> BaseLayoutView:
        view = await create_gestion_view(guild_id, target_id, bot, author_id)

        if view is None:
            return error_container("**Impossible** de charger l'interface de __gestion__.")
        return view
