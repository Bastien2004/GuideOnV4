"""
views/invite/config_view.py — Interface de configuration du système d'invitations.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Section, Separator, TextDisplay

from utils.container_universel import error_container, success_container
from utils.perm_admin import is_admin
from utils.db.models.invite import DEFAULT_ANNOUNCE_MESSAGE
from utils.invite_render import ANNOUNCE_VARIABLES
from utils.invite_rewards import reward_role_problem, revoke_reward_role_from_all
from utils.role_safety import actor_role_problem
from utils.managers.invite_manager import (
    count_ranked,
    load_invite_config,
    reset_guild_stats,
    save_invite_config,
)
from utils.managers.mod_log_manager import send_log

from views._components.base_view import BaseLayoutView
from views._components.select_page import SelectPageView
from views._components.text_modal import TextModal
from utils.settings import settings
from utils.system_colors import system_container

log = logging.getLogger(__name__)

# Références des tâches de fond lancées par ce panneau (retrait du
# rôle-récompense après un reset, rafraîchissement du cache d'invitations) :
# sans référence conservée, asyncio peut ramasser une tâche en cours.
_background_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


# ============================================================
# 📑 Fonctions (UI)
# ============================================================

def _state_btn(active: bool) -> Button:
    """Gestion bouton d'état ON/OFF."""
    return Button(
        label="Activé" if active else "Désactivé",
        style=ButtonStyle.success if active else ButtonStyle.danger,
        emoji="<:valider:1495444292867723284>" if active else "<:annuler:1495444256754761979>",
    )


def _role_label(role_id: Optional[int], guild: discord.Guild) -> str:
    """Gestion affichage du rôle."""
    if role_id is None:
        return "`Non configuré`"
    role = guild.get_role(role_id)
    return role.mention if role is not None else f"`Rôle supprimé (ID {role_id})`"


def _channel_label(channel_id: Optional[int], guild: discord.Guild) -> str:
    """Gestion affichage du salon d'annonce."""
    if channel_id is None:
        return "`Non configuré`"
    channel = guild.get_channel(channel_id)
    return channel.mention if channel is not None else f"`Salon supprimé (ID {channel_id})`"


# ============================================================
# 🧩 Construction de l'interface
# ============================================================

async def create_invite_view(guild_id: int, bot, author_id: Optional[int] = None) -> Optional[BaseLayoutView]:
    """Construit l'interface de configuration."""

    guild = bot.get_guild(guild_id)
    if guild is None:
        log.error("[Invite] Guild %s introuvable dans le cache", guild_id)
        return None

    cfg = await load_invite_config(guild_id)
    enabled = cfg.get("enabled", False)
    reward_role_id = cfg.get("reward_role_id")
    threshold = cfg.get("reward_threshold", 10)
    announce_active = cfg.get("announce_active", False)
    announce_channel_id = cfg.get("announce_channel_id")

    view = BaseLayoutView(owner_id=author_id, timeout=600)
    container = system_container("invite")

    container.add_item(TextDisplay(f"# 📨 Configuration Invitations"))
    container.add_item(Separator())

    if guild.me is not None and not guild.me.guild_permissions.manage_guild:
        container.add_item(TextDisplay(
            "## <:erreur:1495443907281031359> Permission (**Gérer le serveur**) manquante."))
        container.add_item(Separator())

    btn_sys = _state_btn(enabled)
    btn_sys.callback = _cb_toggle(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay("**🔘 Statut du système**\n-# Active ou désactive le suivi des invitations."),
        accessory=btn_sys,
    ))
    container.add_item(Separator())

    if reward_role_id is not None:
        role_btn = Button(label="Retirer", style=ButtonStyle.danger, emoji="<:supprimer:1495444051623809075>")
        role_btn.callback = _cb_clear_role(guild_id, bot, author_id)
    else:
        role_btn = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
        role_btn.callback = _cb_pick_role(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            f"**🎁 Rôle-récompense**\n-# Attribué automatiquement au seuil d'invitations.\n"
            f"-# Actuel : {_role_label(reward_role_id, guild)}"
        ),
        accessory=role_btn,
    ))
    container.add_item(Separator())

    btn_threshold = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
    btn_threshold.callback = _cb_edit_threshold(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            f"**🎯 Seuil requis**\n-# Nombre d'invitations pour obtenir le rôle.\n"
            f"-# Actuel : **{threshold}**"
        ),
        accessory=btn_threshold,
    ))
    container.add_item(Separator())

    btn_announce = _state_btn(announce_active)
    btn_announce.callback = _cb_toggle_announce(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**📨 Annonce \"qui a invité qui\"**\n"
            "-# Message permanent posté à l'arrivée d'un membre."
        ),
        accessory=btn_announce,
    ))
    container.add_item(Separator())

    if announce_channel_id is not None:
        announce_channel_btn = Button(label="Retirer", style=ButtonStyle.danger, emoji="<:supprimer:1495444051623809075>")
        announce_channel_btn.callback = _cb_clear_announce_channel(guild_id, bot, author_id)
    else:
        announce_channel_btn = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
        announce_channel_btn.callback = _cb_pick_announce_channel(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            f"**📢 Salon d'annonce**\n-# Salon où poster le message d'arrivée.\n"
            f"-# Actuel : {_channel_label(announce_channel_id, guild)}"
        ),
        accessory=announce_channel_btn,
    ))
    container.add_item(Separator())

    btn_announce_msg = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
    btn_announce_msg.callback = _cb_edit_announce_message(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**✏️ Message d'annonce**\n"
            "-# Texte posté à l'arrivée d'un membre, personnalisable avec des variables."
        ),
        accessory=btn_announce_msg,
    ))
    vars_btn = Button(label="Liste variables", style=ButtonStyle.secondary, emoji="<:info:1495443961144152094>")
    vars_btn.callback = _cb_show_variables(author_id)
    container.add_item(Section(
        TextDisplay("**📌 Variables**\n-# Les variables utilisables dans le message d'annonce."),
        accessory=vars_btn,
    ))
    container.add_item(Separator())

    ranked = await count_ranked(guild_id)
    btn_reset = Button(label="Réinitialiser", style=ButtonStyle.danger, emoji="<:recharger:1495444327629852703>")
    btn_reset.callback = _cb_reset_leaderboard(guild_id, bot, author_id)
    container.add_item(Section(
        TextDisplay(
            "**🧹 Réinitialiser le classement**\n"
            "-# Remet à zéro les compteurs de **tous** les membres (bonus compris) et retire le rôle-récompense.\n"
            f"-# Membres actuellement classés : **{ranked}**"
        ),
        accessory=btn_reset,
    ))
    container.add_item(Separator())

    doc_btn = Button(label="Documentation", style=ButtonStyle.link, url=settings.doc_url, emoji="📚")
    container.add_item(ActionRow(doc_btn))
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
        member = interaction.user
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
    new_view = await create_invite_view(guild_id, bot, author_id)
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
        current = (await load_invite_config(guild_id)).get("enabled", False)
        await save_invite_config(guild_id, {"enabled": not current})
        await _rerender(interaction, guild_id, bot, author_id)

        # Cache des invitations du listener : construit dès l'activation
        # (sinon le premier join n'était pas attribué, voire attribué à
        # tort via un cache partiel — audit 2026-12-01, n°5), libéré à la
        # désactivation. En tâche de fond : guild.invites() peut prendre
        # plus que le délai de réponse d'une interaction.
        cog = bot.get_cog("InviteListener")
        guild = bot.get_guild(guild_id)
        if cog is not None and guild is not None:
            if not current:
                _spawn(cog.refresh_guild(guild))
            else:
                cog.drop_guild(guild_id)
    return cb


def _cb_clear_role(guild_id, bot, author_id):
    """Gère le bouton de suppression de rôle."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_invite_config(guild_id, {"reward_role_id": None})
        await _rerender(interaction, guild_id, bot, author_id)
    return cb


async def _validate_role_for_invite(interaction: Interaction, role_id: int) -> Optional[str]:
    """Vérification du rôle (hiérarchie, rôle géré, @everyone et, depuis le
    2026-12-01, permissions sensibles — audit invitations n°6)."""
    guild = interaction.guild
    if guild is None:
        return "Serveur introuvable."
    role = guild.get_role(role_id)
    return reward_role_problem(guild, role) or actor_role_problem(interaction.user, role)


def _cb_pick_role(guild_id, bot, author_id):
    """Gère le bouton du sélection du rôle."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        cfg = await load_invite_config(guild_id)

        async def _on_save(role_id: int) -> None:
            await save_invite_config(guild_id, {"reward_role_id": role_id})

        async def _build_return_view():
            return await create_invite_view(guild_id, bot, author_id)

        await interaction.response.edit_message(
            view=SelectPageView(
                kind="role",
                title="🎁 Rôle-récompense",
                description="-# Attribué automatiquement au seuil d'invitations.",
                current_value=cfg.get("reward_role_id"),
                owner_id=author_id,
                on_save=_on_save,
                build_return_view=_build_return_view,
                validate=_validate_role_for_invite,
            )
        )
    return cb


def _cb_toggle_announce(guild_id, bot, author_id):
    """Gère le bouton d'activation de l'annonce "qui a invité qui"."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        current = (await load_invite_config(guild_id)).get("announce_active", False)
        await save_invite_config(guild_id, {"announce_active": not current})
        await _rerender(interaction, guild_id, bot, author_id)
    return cb


def _cb_clear_announce_channel(guild_id, bot, author_id):
    """Gère le bouton de suppression du salon d'annonce."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return
        await save_invite_config(guild_id, {"announce_channel_id": None})
        await _rerender(interaction, guild_id, bot, author_id)
    return cb


async def _validate_channel_for_announce(interaction: Interaction, channel_id: int) -> Optional[str]:
    """Vérification du salon (mêmes permissions que bienvenue : envoi + lecture)."""
    guild = interaction.guild
    channel = guild.get_channel(channel_id) if guild else None
    if isinstance(channel, discord.TextChannel) and guild.me is not None:
        perms = channel.permissions_for(guild.me)
        if not (perms.send_messages and perms.view_channel):
            return f"Je ne peux pas écrire dans {channel.mention}."
    return None


def _cb_pick_announce_channel(guild_id, bot, author_id):
    """Gère le bouton de sélection du salon d'annonce."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        cfg = await load_invite_config(guild_id)

        async def _on_save(channel_id: int) -> None:
            await save_invite_config(guild_id, {"announce_channel_id": channel_id})

        async def _build_return_view():
            return await create_invite_view(guild_id, bot, author_id)

        await interaction.response.edit_message(
            view=SelectPageView(
                kind="channel",
                title="📢 Salon d'annonce",
                description="-# Salon où poster le message \"qui a invité qui\".",
                current_value=cfg.get("announce_channel_id"),
                owner_id=author_id,
                on_save=_on_save,
                build_return_view=_build_return_view,
                validate=_validate_channel_for_announce,
            )
        )
    return cb


def _cb_edit_announce_message(guild_id, bot, author_id):
    """Gère le bouton d'édition du template du message d'annonce."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        current = (await load_invite_config(guild_id)).get("announce_message", DEFAULT_ANNOUNCE_MESSAGE)

        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            if not value:
                await inter.response.send_message(
                    view=error_container("Le message ne peut pas être **vide**."),
                    ephemeral=True,
                )
                return
            await save_invite_config(guild_id, {"announce_message": value})
            await _rerender(inter, guild_id, bot, author_id)

        modal = TextModal(
            title="✏️ Message d'annonce",
            # 2026-10-04 (Paul, bug prod) : discord.ui.TextInput.label est
            # limité à 45 caractères par l'API Discord — l'ancien libellé
            # ("Variables : {mention} {user} {inviter} {server}
            # {member_count}", 62 caractères) faisait échouer l'ouverture du
            # modal avec un 400 "Invalid Form Body ... label: Must be
            # between 1 and 45 in length" à CHAQUE clic sur "Modifier" : le
            # modal ne s'ouvrait jamais, impossible de changer le message
            # d'annonce. Raccourci pour rester sous la limite ; {user},
            # {server} et {member_count} restent utilisables, juste plus
            # listés ici (2026-10-05 : {nombre_invite} ajouté à la place
            # de {server} pour rester sous les 45 caractères).
            label="Message (voir « Liste variables »)",
            placeholder=DEFAULT_ANNOUNCE_MESSAGE,
            default=current,
            min_length=1,
            max_length=500,
            style=discord.TextStyle.paragraph,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def build_variables_view(author_id: Optional[int]) -> BaseLayoutView:
    """Liste des variables du message d'annonce (message privé)."""
    view = BaseLayoutView(owner_id=author_id, timeout=120)
    c = system_container("invite")
    c.add_item(TextDisplay("# 📌 Variables disponibles"))
    c.add_item(Separator())
    c.add_item(TextDisplay("\n".join(f"`{var}` — {desc}" for var, desc in ANNOUNCE_VARIABLES)))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# Exemple : {mention} a été invité par {inviter} ({nombre_invite} invitations) · compte créé {account_age}"))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# GuideOn Studio"))
    view.add_item(c)
    return view


def _cb_show_variables(author_id):
    """Affiche la liste des variables (lecture seule : aucun droit admin requis au-delà de l'accès au menu)."""
    async def cb(interaction: Interaction):
        await interaction.response.send_message(view=build_variables_view(author_id), ephemeral=True)
    return cb


def _cb_reset_leaderboard(guild_id, bot, author_id):
    """Gère le bouton de réinitialisation complète du classement (admin)."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        async def on_submit(inter: Interaction, value: str):
            if value.strip().upper() != "RESET":
                await inter.response.send_message(
                    view=error_container("Confirmation invalide : tape `RESET` pour confirmer. Rien n'a été modifié."),
                    ephemeral=True,
                )
                return
            # Revérification au moment de valider (le modal a pu rester
            # ouvert pendant un changement de permissions).
            if not is_admin(inter):
                await inter.response.send_message(
                    view=error_container("Vous devez être **Administrateur** pour effectuer cette **action**."),
                    ephemeral=True,
                )
                return

            await inter.response.defer()
            result = await reset_guild_stats(guild_id)
            cfg = await load_invite_config(guild_id)

            guild = bot.get_guild(guild_id)
            role_note = ""
            if guild is not None and cfg.get("reward_role_id") is not None:
                role = guild.get_role(cfg["reward_role_id"])
                holders = len([m for m in role.members if not m.bot]) if role is not None else 0
                if holders:
                    _spawn(revoke_reward_role_from_all(guild, cfg))
                    role_note = f"\n-# Retrait du rôle-récompense en cours pour **{holders}** membre(s)."

            log.info(
                "[Invite] Classement réinitialisé guild=%s par %s : %s",
                guild_id, inter.user.id, result,
            )
            await send_log(guild_id, "mod_action", [
                ("Modérateur", inter.user.mention, True),
                ("Action", "Réinitialisation du classement d'invitations", True),
                ("Détail", f"{result['stats_deleted']} compteur(s) supprimé(s)", False),
            ])

            await _rerender(inter, guild_id, bot, author_id)
            await inter.followup.send(
                view=success_container(
                    f"Classement d'invitations **réinitialisé** "
                    f"({result['stats_deleted']} membre(s) remis à zéro).{role_note}"
                ),
                ephemeral=True,
            )

        modal = TextModal(
            title="Réinitialiser le classement",
            label="Tape RESET pour confirmer",
            placeholder="RESET",
            default="",
            min_length=1,
            max_length=10,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


def _cb_edit_threshold(guild_id, bot, author_id):
    """Gère le bouton d'édition du nombre seuil."""
    check = _guard(author_id)
    async def cb(interaction: Interaction):
        if not await check(interaction):
            return

        current = (await load_invite_config(guild_id)).get("reward_threshold", 10)

        async def on_submit(inter: Interaction, value: str):
            value = value.strip()
            try:
                n = int(value)
            except ValueError:
                await inter.response.send_message(
                    view=error_container("Le seuil doit être un **nombre entier**."),
                    ephemeral=True,
                )
                return
            if n <= 0:
                await inter.response.send_message(
                    view=error_container("Le seuil doit être **supérieur à 0**."),
                    ephemeral=True,
                )
                return
            if n > 10_000:
                await inter.response.send_message(
                    view=error_container("Le seuil doit être **inférieur ou égal à 10 000**."),
                    ephemeral=True,
                )
                return
            await save_invite_config(guild_id, {"reward_threshold": n})
            await _rerender(inter, guild_id, bot, author_id)

        modal = TextModal(
            title="🎯 Modifier le seuil",
            label="Nombre d'invitations requis",
            placeholder="Ex : 10",
            default=str(current),
            min_length=1,
            max_length=6,
            style=discord.TextStyle.short,
            on_submit=on_submit,
        )
        await interaction.response.send_modal(modal)
    return cb


# ============================================================
# 📑 CallBack
# ============================================================

class InviteConfigView:
    @classmethod
    async def create(cls, guild_id: int, author_id: int, bot):
        view = await create_invite_view(guild_id, bot, author_id)
        
        if view is None:
            return error_container("**Impossible** de charger la __configuration__ (serveur introuvable).")
        return view