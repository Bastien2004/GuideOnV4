"""
views/ticket/panel_public_view.py — Vue publique persistante d'un panel.
"""

from __future__ import annotations

import logging
import time

import discord
from discord import MediaGalleryItem
from discord.ui import ActionRow, Button, LayoutView, MediaGallery, Separator, TextDisplay

from utils.boutique.gold_manager import is_gold
from utils.boutique.vip_manager import is_vip
from utils.container_universel import error_container, success_container

from utils.managers import ticket_manager as tm
from utils.ticket_limits import (
    DEFAULT_PANEL_EMOJI,
    MAX_TICKETS_PANEL_DEFAULT,
    MAX_TICKETS_PANEL_GOLD,
    MAX_TICKETS_USER_DEFAULT,
    MAX_TICKETS_USER_VIP,
    TICKET_COOLDOWN_SECONDS,
    TICKET_RAISON_MAX_LENGTH,
)
from views.ticket._helpers import pick_ticket_category
from utils.system_colors import system_container

log = logging.getLogger(__name__)

OPEN_PREFIX = "ticket_open:"

_open_cooldowns: dict[tuple[int, str, int], int] = {}


# ============================================================
# 🎫 Vue publique du panel (persistante)
# ============================================================

class PanelPublicView(LayoutView):
    """Vue persistante : titre + message + bouton d'ouverture."""

    def __init__(
        self,
        panel_id: str,
        guild_id: int,
        title: str = "",
        message: str = "",
        emoji: str | None = None,
        image_url: str | None = None,
        image_attachment: str | None = None,
    ):
        """image_attachment : nom de la pièce jointe recadrée envoyée avec le
        message (cf. panel_banner) ; sinon l'image est affichée depuis image_url."""
        super().__init__(timeout=None)
        self.panel_id = panel_id
        self.guild_id = guild_id

        panel_emoji = emoji or DEFAULT_PANEL_EMOJI

        container = system_container("ticket")
        if title:
            container.add_item(TextDisplay(f"# {panel_emoji} {title}"))
            container.add_item(Separator())
        if message:
            container.add_item(TextDisplay(message))
            container.add_item(Separator())
        if image_url:
            media = f"attachment://{image_attachment}" if image_attachment else image_url
            container.add_item(MediaGallery(MediaGalleryItem(media=media)))
            container.add_item(Separator())

        row = ActionRow(OpenTicketButton(panel_id, emoji=panel_emoji))
        container.add_item(row)
        self.add_item(container)

    @classmethod
    def from_panel(cls, panel: dict) -> "PanelPublicView":
        """Construit la vue depuis un dict panel (manager.to_dict())."""
        return cls(
            panel_id=panel["panel_id"],
            guild_id=panel["guild_id"],
            title=panel.get("title", "Support"),
            message=panel.get("panel_message", "Cliquez ci-dessous pour ouvrir un ticket."),
            emoji=panel.get("panel_emoji"),
            image_url=panel.get("panel_image_url"),
        )


PANEL_BANNER_STEM = "panel"


async def panel_banner(image_url: str | None) -> tuple[str | None, list[discord.File]]:
    """(nom de la pièce jointe, [fichier]) pour l'image recadrée en bandeau 8:1.

    (None, []) sans image ou si le recadrage échoue : l'image d'origine est
    alors affichée depuis son lien, comme avant.
    """
    if not image_url:
        return None, []
    from utils.image_banner import banner_file, banner_from_url
    banner = await banner_from_url(image_url)
    if banner is None:
        return None, []
    f = banner_file(banner, PANEL_BANNER_STEM)
    return f.filename, [f]


async def send_or_edit_panel(channel, view_kwargs: dict, message_id: int | None):
    """Poste le panel (ou modifie l'ancien message) avec son bandeau recadré.

    À la modification, les pièces jointes sont REMPLACÉES (nouvelle image, ou
    plus d'image). Lève discord.HTTPException si Discord refuse l'envoi.
    """
    name, files = await panel_banner(view_kwargs.get("image_url"))
    view = PanelPublicView(**view_kwargs, image_attachment=name)
    if message_id:
        try:
            msg = await channel.fetch_message(message_id)
            await msg.edit(view=view, attachments=files)
            return msg, view
        except discord.HTTPException:
            name, files = await panel_banner(view_kwargs.get("image_url"))  # fichiers déjà lus : on les refait
            view = PanelPublicView(**view_kwargs, image_attachment=name)
    msg = await channel.send(view=view, files=files)
    return msg, view


class OpenTicketButton(Button):
    """Bouton persistant d'ouverture. panel_id encodé dans le custom_id."""

    def __init__(self, panel_id: str, *, emoji: str | None = None):
        super().__init__(
            label="Ouvrir un ticket",
            style=discord.ButtonStyle.primary,
            emoji=emoji or DEFAULT_PANEL_EMOJI,
            custom_id=f"{OPEN_PREFIX}{panel_id}",
        )
        self.panel_id = panel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild_id
        panel = await tm.get_panel(guild_id, self.panel_id)
        if not panel:
            return await interaction.response.send_message(
                view=error_container("Panel introuvable."), ephemeral=True
            )

        user = interaction.user
        now = int(time.time())

        # ── Cooldown ouverture (mémoire) ──
        key = (guild_id, self.panel_id, user.id)
        last = _open_cooldowns.get(key, 0)
        rem = TICKET_COOLDOWN_SECONDS - (now - last)
        if rem > 0:
            return await interaction.response.send_message(
                view=error_container(
                    f"⏳ Merci d'attendre **{rem}s** avant d'ouvrir un nouveau ticket."
                ),
                ephemeral=True,
            )

        # ── Limite tickets simultanés / utilisateur ──
        max_user = MAX_TICKETS_USER_VIP if is_vip(user.id) else MAX_TICKETS_USER_DEFAULT
        user_count = await tm.count_user_tickets_on_panel(guild_id, self.panel_id, user.id)
        if user_count >= max_user:
            return await interaction.response.send_message(
                view=error_container(
                    f"Vous avez déjà **{user_count}** ticket(s) ouvert(s) sur ce panel.\n"
                    f"-# Limite : {max_user} ticket(s) simultané(s)."
                ),
                ephemeral=True,
            )

        # ── Limite tickets ouverts / panel ──
        max_panel = MAX_TICKETS_PANEL_GOLD if is_gold(guild_id) else MAX_TICKETS_PANEL_DEFAULT
        if panel.get("open_tickets_count", 0) >= max_panel:
            return await interaction.response.send_message(
                view=error_container(
                    f"Ce panel a atteint sa limite de **{max_panel}** tickets ouverts.\n"
                    f"-# Merci de revenir plus tard."
                ),
                ephemeral=True,
            )

        # ── Modal de création ──
        await interaction.response.send_modal(CreateTicketModal(self.panel_id))
        _open_cooldowns[key] = now


# ============================================================
# 📝 Modal de création
# ============================================================

class CreateTicketModal(discord.ui.Modal):
    def __init__(self, panel_id: str):
        super().__init__(title="Ouverture de ticket")
        self.panel_id = panel_id
        self.raison = discord.ui.TextInput(
            label="Raison",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=TICKET_RAISON_MAX_LENGTH,
        )
        self.add_item(self.raison)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild, user = interaction.guild, interaction.user
        guild_id = guild.id
        panel = await tm.get_panel(guild_id, self.panel_id)
        if not panel:
            return await interaction.followup.send(
                view=error_container("Panel introuvable."), ephemeral=True
            )

        # ── Vérif ban ticket (rôle Discord) ──
        ban_role_id = panel.get("role_ban_ticket_id")
        if ban_role_id:
            ban_role = guild.get_role(int(ban_role_id))
            if ban_role is None:
                try:
                    ban_role = discord.utils.get(await guild.fetch_roles(), id=int(ban_role_id))
                except discord.HTTPException:
                    ban_role = None
            if ban_role and isinstance(user, discord.Member) and ban_role in user.roles:
                return await interaction.followup.send(
                    view=error_container("Vous êtes actuellement banni des tickets sur ce panel."),
                    ephemeral=True,
                )

        # ── Choix de la catégorie (principale, ou secours si pleine/absente) ──
        # Vérifié AVANT de réserver un numéro de ticket : si aucune catégorie
        # n'est disponible nulle part, inutile de consommer un numéro pour un
        # ticket qui ne pourra pas être créé.
        category, used_backup = pick_ticket_category(guild, panel)
        if category is None:
            log.warning(
                "[TICKET] Aucune catégorie disponible (principale et secours pleines/absentes) "
                "guild=%s panel=%s", guild_id, self.panel_id,
            )
            return await interaction.followup.send(
                view=error_container(
                    "Impossible d'ouvrir un ticket pour le moment : la catégorie de tickets "
                    "est pleine et aucune catégorie de secours disponible n'est configurée.\n"
                    "-# Merci de contacter un administrateur du serveur."
                ),
                ephemeral=True,
            )
        if used_backup:
            log.warning(
                "[TICKET] Catégorie principale pleine/indisponible, bascule sur la catégorie "
                "de secours %s | guild=%s panel=%s", category.id, guild_id, self.panel_id,
            )

        # ── Réservation du numéro de ticket ──
        ticket_num = await tm.reserve_ticket_number(guild_id, self.panel_id)
        if ticket_num is None:
            return await interaction.followup.send(
                view=error_container("Impossible de réserver un numéro de ticket."),
                ephemeral=True,
            )
        ticket_name = f"ticket-{ticket_num}"

        # ── Overwrites du salon ──
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True,
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True,
                manage_channels=True, read_message_history=True,
                attach_files=True,
            ),
        }
        for rid in panel.get("staff_roles", []):
            role = guild.get_role(int(rid))
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, attach_files=True,
                )

        try:
            channel = await guild.create_text_channel(
                name=ticket_name, category=category, overwrites=overwrites
            )
        except discord.HTTPException as e:
            return await interaction.followup.send(
                view=error_container(f"Impossible de créer le salon : `{e}`"),
                ephemeral=True,
            )

        # ── Message welcome + toolbar ──
        from views.ticket.welcome_view import WelcomeView

        ping_role_id = panel.get("ping_role_id")
        welcome = WelcomeView(
            channel_id=channel.id,
            guild_id=guild_id,
            ticket_number=ticket_num,
            creator_mention=user.mention,
            raison=self.raison.value,
            ping_role_id=ping_role_id,
        )
        msg = await channel.send(view=welcome)
        try:
            await msg.pin()
        except discord.HTTPException:
            pass

        # ── Persistance DB (insert + incr open_count atomique) ──
        try:
            await tm.create_ticket(
                channel_id=channel.id,
                guild_id=guild_id,
                panel_id=self.panel_id,
                creator_id=user.id,
                ticket_number=ticket_num,
                original_name=ticket_name,
                pseudo=str(user),
                raison=self.raison.value,
                opened_at=int(time.time()),
                welcome_message_id=msg.id,
            )
        except ValueError:
            try:
                await channel.delete(reason="Création de ticket annulée (panel introuvable)")
            except discord.HTTPException:
                pass
            return await interaction.followup.send(
                view=error_container("Le panel a été supprimé pendant l'ouverture."),
                ephemeral=True,
            )

        log.info("[TICKET] Ouverture | guild=%s panel=%s channel=%s(%s) numero=%s créateur=%s(%s)",
            guild_id, self.panel_id, channel.name, channel.id, ticket_num, user, user.id,
        )

        await interaction.followup.send(
            view=success_container(f"Ticket ouvert : {channel.mention}"),
            ephemeral=True,
        )