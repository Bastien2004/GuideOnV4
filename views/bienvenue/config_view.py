"""
views/bienvenue/config_view.py — Interface de configuraion du système de bienvenue.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Container, Section, Separator, TextDisplay

from utils.bienvenue_render import (
    build_bienvenue_embed,
    custom_banner,
    build_bienvenue_view,
    is_valid_image_url,
    render_template,
    resolve_image_url,
)

from utils.boutique.gold_manager import is_gold, send_gold_error
from utils.container_universel import error_container, send_ephemeral
from utils.db.models.bienvenue import BienvenueFormat
from utils.managers.bienvenue_manager import load_bienvenue_config, save_bienvenue_config
from utils.perm_admin import is_admin
from views._components.base_view import BaseLayoutView
from views._components.select_page import SelectPageView
from views._components.text_modal import TextModal
from utils.settings import settings
from utils.system_colors import system_container

log = logging.getLogger(__name__)


# ============================================================
# 🔩 Paramètres
# ============================================================

VARIABLES_HELP_SHORT = "Vous disposez de **plusieurs variables** pour __personnaliser__\nvos **message** de __bienvenue__ et de __départ__."

VARIABLES_FULL = [
    ("{user}", "Nom affiché du membre (comme {display_name})."),
    ("{display_name}", "Nom d'affichage du membre."),
    ("{username}", "Nom d'utilisateur Discord du membre (ex : paul_62)."),
    ("{mention}", "Mention du membre (@membre)."),
    ("{id}", "ID Discord du membre."),
    ("{member_created_at}", "Date de création du compte Discord (JJ/MM/AAAA)."),
    ("{server}", "Nom du serveur."),
    ("{member_count}", "Nombre de membres du serveur."),
    ("{guild_created_at}", "Date de création du serveur (JJ/MM/AAAA)."),
]

KIND_LABELS = {
    "arrive": ("🛬", "Arrivée", "arrivee"),
    "depart": ("🛫", "Départ", "depart"),
}


# ============================================================
# 🔩 Fonctions utilitaires
# ============================================================

def _state_btn(active: bool, label_on: str = "Activé", label_off: str = "Désactivé") -> Button:
    """Renvoie un bouton d'état ON/OFF selon le statut."""
    return Button(
        label=label_on if active else label_off,
        style=ButtonStyle.success if active else ButtonStyle.danger,
        emoji="<:valider:1495444292867723284>" if active else "<:annuler:1495444256754761979>",
    )


async def create_bienvenue_view(guild_id: int, bot, author_id: Optional[int] = None, page: str = "main") -> Optional[BaseLayoutView]:
    """Construit l'interface de configuration bienvenue."""

    guild = bot.get_guild(guild_id)
    if guild is None:
        log.error("[Bienvenue] Guild %s introuvable dans le cache", guild_id)
        return None

    cfg = await load_bienvenue_config(guild_id)
    gold = is_gold(guild_id)
    return BienvenueView(guild=guild, bot=bot, author_id=author_id, cfg=cfg, gold=gold, page=page)


# ============================================================
# 🧩 Class principale
# ============================================================

class BienvenueView(BaseLayoutView):
    def __init__(self, *, guild: discord.Guild, bot, author_id: Optional[int], cfg: dict, gold: bool, page: str = "main"):
        super().__init__(owner_id=author_id, timeout=600)
        self.guild = guild
        self.bot = bot
        self.cfg = cfg
        self.gold = gold
        self.page = page
        self._build()


    async def interaction_check(self, interaction: Interaction) -> bool:
        """Auteur de la commande (cf. BaseLayoutView) ET toujours administrateur."""
        if not await super().interaction_check(interaction):
            return False
        if not is_admin(interaction):
            await send_ephemeral(interaction, error_container(
                "Vous devez être **Administrateur** pour effectuer cette **action**."))
            return False
        return True


    async def _rerender(self, interaction: Interaction, *, page: Optional[str] = None) -> None:
        """Recharge la config depuis la DB et met à jour l'interface."""

        new_cfg = await load_bienvenue_config(self.guild.id)

        new_view = BienvenueView(
            guild=self.guild, bot=self.bot, author_id=self.owner_id,
            cfg=new_cfg, gold=is_gold(self.guild.id),
            page=page if page is not None else self.page,
        )
        await self.push_update(interaction, view=new_view)


    def _build(self) -> None:
        """Construit la page demandée."""

        c = system_container("config")
        if self.page in ("arrive", "depart"):
            self._build_detail(c, self.page)
        else:
            self._build_main(c)
        self.add_item(c)


    def _build_main(self, c: Container) -> None:
        """Construit la page principale de l'interface."""

        cfg = self.cfg
        system_active = cfg.get("system_active", False)


        c.add_item(TextDisplay("# 👋 Configuration Bienvenue"))
        c.add_item(Separator())

        btn_sys = _state_btn(system_active)
        btn_sys.callback = self._cb_toggle_system
        c.add_item(Section(
            TextDisplay(
            "**🔘 Statut du système**\n"
            "-# Active ou désactive le système de bienvenue."
        ),
        accessory=btn_sys
        ))
        c.add_item(Separator())

        for key, (emoji, label, _) in KIND_LABELS.items():
            active = cfg.get(f"{key}_active", False)
            channel_id = cfg.get(f"{key}_channel_id")
            fmt = cfg.get(f"{key}_format", BienvenueFormat.EMBED.value)
            fmt_label = "Embed" if fmt == BienvenueFormat.EMBED.value else "Texte"
            ch_txt = f"<#{channel_id}>" if channel_id else "__Aucun salon__"
            state_txt = "🟢 ON" if active else "🔴 OFF"

            open_btn = Button(label="Configurer", style=ButtonStyle.secondary, emoji="<:parametre:1495444004328706059>")
            open_btn.callback = self._make_cb_open(key)
            c.add_item(Section(
                TextDisplay(f"**{emoji} {label}** — {state_txt}\n-# {ch_txt} · format {fmt_label}"),
                accessory=open_btn,
            ))
            c.add_item(Separator())

        c.add_item(TextDisplay(f"### 📌 __Variables__ :\n{VARIABLES_HELP_SHORT}"))
        c.add_item(Separator())

        vars_btn_main = Button(
            label="Liste des variables",
            style=ButtonStyle.secondary,
            emoji="<:info:1495443961144152094>",
        )
        vars_btn_main.callback = self._cb_show_variables

        doc_btn = Button(
            label="Documentation",
            style=ButtonStyle.link,
            url=settings.doc_url,
            emoji="📚",
        )

        c.add_item(ActionRow(vars_btn_main, doc_btn))
        c.add_item(Separator())
        c.add_item(TextDisplay("-# GuideOn Studio"))


    def _build_detail(self, c: Container, kind: str) -> None:
        """Construit la page de gestion arrivée ou départ"""

        cfg = self.cfg
        active = cfg.get(f"{kind}_active", False)
        image_url = cfg.get(f"{kind}_image_url")
        fmt = cfg.get(f"{kind}_format", BienvenueFormat.EMBED.value)
        is_embed = fmt == BienvenueFormat.EMBED.value

        title1 = "# 👋 Configuration arrivée"
        title2 = "# 🍃 Configuration départ"

        c.add_item(TextDisplay(title1 if kind == "arrive" else title2))
        c.add_item(Separator())

        btn_active = _state_btn(active, label_on="Actif", label_off="Inactif")
        btn_active.callback = self._make_cb_toggle_kind(kind)
        c.add_item(Section(TextDisplay("➤ **État du message**"), accessory=btn_active))
        c.add_item(Separator())


        btn_channel = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
        btn_channel.callback = self._make_cb_pick_channel(kind)
        c.add_item(Section(TextDisplay("➤ **Salon**"), accessory=btn_channel))
        c.add_item(Separator())


        btn_msg = Button(label="Modifier", style=ButtonStyle.secondary, emoji="<:modifier:1495444144712192003>")
        btn_msg.callback = self._make_cb_edit_message(kind)
        c.add_item(Section(TextDisplay("➤ **Message**"), accessory=btn_msg))
        c.add_item(Separator())


        btn_embed = Button(
            label="Embed", style=ButtonStyle.primary if is_embed else ButtonStyle.secondary,
            emoji="🖼️", disabled=is_embed,
        )
        btn_text = Button(
            label="Texte", style=ButtonStyle.primary if not is_embed else ButtonStyle.secondary,
            emoji="📄", disabled=not is_embed,
        )
        btn_embed.callback = self._make_cb_set_format(kind, BienvenueFormat.EMBED.value)
        btn_text.callback = self._make_cb_set_format(kind, BienvenueFormat.TEXT.value)
        c.add_item(TextDisplay("➤ **Format**"))
        c.add_item(ActionRow(btn_embed, btn_text))
        c.add_item(Separator())


        if not self.gold:
            lock_btn = Button(label="Gold+", style=ButtonStyle.blurple, emoji="✨")
            lock_btn.callback = self._cb_gold_lock
            c.add_item(Section(TextDisplay("➤ **Image**"), accessory=lock_btn))
        elif image_url:
            btn_rm_img = Button(label="Retirer", style=ButtonStyle.danger, emoji="<:supprimer:1495444051623809075>")
            btn_rm_img.callback = self._make_cb_remove_image(kind)
            c.add_item(Section(TextDisplay("➤ **Image**"), accessory=btn_rm_img))
        else:
            btn_img = Button(label="Ajouter", style=ButtonStyle.secondary, emoji="<:plus:1495444111505752154>")
            btn_img.callback = self._make_cb_edit_image(kind)
            c.add_item(Section(TextDisplay("➤ **Image**"), accessory=btn_img))
        c.add_item(Separator())


        vars_btn = Button(label="Liste variables", style=ButtonStyle.secondary, emoji="<:info:1495443961144152094>")
        vars_btn.callback = self._cb_show_variables
        c.add_item(Section(TextDisplay("➤ **Variables**"), accessory=vars_btn))
        c.add_item(Separator())

        back_btn = Button(label="Retour", style=ButtonStyle.secondary, emoji="<:precedent:1515658763913138236>")
        back_btn.callback = self._cb_back
        preview_btn = Button(label="Aperçu", style=ButtonStyle.secondary, emoji="👁️")
        preview_btn.callback = self._make_cb_preview(kind)
        c.add_item(ActionRow(back_btn, preview_btn))

        c.add_item(Separator())
        c.add_item(TextDisplay("-# GuideOn Studio"))


    # ============================================================
    # 🔩 Fonctions utilitaires (CallBacks + Navigation)
    # ============================================================

    def _make_cb_open(self, kind: str):
        """Gestion callbakcs page de config."""
        async def cb(interaction: Interaction):
            await self._rerender(interaction, page=kind)
        return cb


    async def _cb_back(self, interaction: Interaction) -> None:
        """Retour à la page principale."""
        await self._rerender(interaction, page="main")


    async def _cb_toggle_system(self, interaction: Interaction) -> None:
        """Gestion toggle on/off."""
        current = self.cfg.get("system_active", False)
        await save_bienvenue_config(self.guild.id, {"system_active": not current})
        await self._rerender(interaction)


    async def _cb_gold_lock(self, interaction: Interaction) -> None:
        """Affiche un message d'erreur si le serveur n'est pas Gold+."""
        await send_gold_error(interaction)


    async def _cb_show_variables(self, interaction: Interaction) -> None:
        """Affiche la liste complète des variables."""

        lines = [f"`{var}` — {desc}" for var, desc in VARIABLES_FULL]
        view = BaseLayoutView(owner_id=self.owner_id, timeout=120)

        c = system_container("config")
        c.add_item(TextDisplay("# 📌 Variables disponibles"))
        c.add_item(Separator())
        c.add_item(TextDisplay("\n".join(lines)))
        c.add_item(Separator())
        c.add_item(TextDisplay("-# GuideOn Studio."))
        view.add_item(c)
        await interaction.response.send_message(view=view, ephemeral=True)


    def _make_cb_toggle_kind(self, kind: str):
        """Active/désactive le message d'arrivée ou de départ."""

        async def cb(interaction: Interaction):
            current = self.cfg.get(f"{kind}_active", False)
            await save_bienvenue_config(self.guild.id, {f"{kind}_active": not current})
            await self._rerender(interaction, page=kind)
        return cb


    def _make_cb_set_format(self, kind: str, fmt: str):
        """Change le format du message (embed ou texte)."""

        async def cb(interaction: Interaction):
            await save_bienvenue_config(self.guild.id, {f"{kind}_format": fmt})
            await self._rerender(interaction, page=kind)
        return cb


    def _make_cb_edit_message(self, kind: str):
        """Ouvre le modal de configuration du message."""

        _, label, _ = KIND_LABELS[kind]
        async def cb(interaction: Interaction):
            current = self.cfg.get(f"{kind}_message", "")

            async def on_submit(inter: Interaction, value: str):
                await save_bienvenue_config(self.guild.id, {f"{kind}_message": value.strip()})
                await self._rerender(inter, page=kind)

            modal = TextModal(
                title=f"✏️ Message — {label}",
                label="Message",
                placeholder="Variables : {user}, {mention}, {server}, {member_count} ...",
                default=current,
                min_length=1,
                max_length=2000,
                style=discord.TextStyle.paragraph,
                on_submit=on_submit,
            )
            await interaction.response.send_modal(modal)
        return cb


    def _make_cb_edit_image(self, kind: str):
        """"Ouvre le modal de configuration de l'image."""

        _, label, _ = KIND_LABELS[kind]
        async def cb(interaction: Interaction):
            if not is_gold(self.guild.id):
                await send_gold_error(interaction)
                return
            current = self.cfg.get(f"{kind}_image_url") or ""

            async def on_submit(inter: Interaction, value: str):
                value = value.strip()
                if value and not is_valid_image_url(value):
                    await send_ephemeral(inter, error_container(
                        "URL d'image invalide.\n"
                        "-# Formats acceptés : .png .jpg .gif .webp, ou un lien Discord/Imgur."
                    ))
                    return
                await save_bienvenue_config(self.guild.id, {f"{kind}_image_url": value or None})
                await self._rerender(inter, page=kind)

            modal = TextModal(
                title=f"🖼️ Image — {label}",
                label="URL de l'image",
                placeholder="https://cdn.discordapp.com/... ou https://i.imgur.com/...",
                default=current,
                min_length=0,
                max_length=500,
                required=False,
                on_submit=on_submit,
            )
            await interaction.response.send_modal(modal)
        return cb


    def _make_cb_remove_image(self, kind: str):
        """Supprime l'image personnalisée."""

        async def cb(interaction: Interaction):
            await save_bienvenue_config(self.guild.id, {f"{kind}_image_url": None})
            await self._rerender(interaction, page=kind)
        return cb


    def _make_cb_pick_channel(self, kind: str):
        """Envoie l'interface de sélection."""

        async def _validate(inter: Interaction, channel_id: int) -> Optional[str]:
            channel = inter.guild.get_channel(channel_id) if inter.guild else None
            if isinstance(channel, discord.TextChannel):
                perms = channel.permissions_for(inter.guild.me)
                missing = [label for ok, label in (
                    (perms.view_channel, "Voir le salon"),
                    (perms.send_messages, "Envoyer des messages"),
                    (perms.embed_links, "Intégrer des liens"),
                    (perms.attach_files, "Joindre des fichiers"),
                ) if not ok]
                if missing:
                    return (
                        f"Il me manque des permissions dans {channel.mention} : **{', '.join(missing)}**.\n"
                        "-# « Intégrer des liens » et « Joindre des fichiers » servent au format embed et à son image."
                    )
            return None

        async def _on_save(channel_id: int) -> None:
            await save_bienvenue_config(self.guild.id, {f"{kind}_channel_id": channel_id})

        async def _build_return_view():
            return await create_bienvenue_view(self.guild.id, self.bot, self.owner_id, page=kind)

        async def cb(interaction: Interaction):

            arr = "👋 Salon d'arrivée"
            dep = "🍃 Salon de départ" 

            titre = arr if kind == "arrive" else dep

            await interaction.response.edit_message(
                view=SelectPageView(
                    kind="channel",
                    title=titre,
                    current_value=self.cfg.get(f"{kind}_channel_id"),
                    owner_id=self.owner_id,
                    on_save=_on_save,
                    build_return_view=_build_return_view,
                    validate=_validate,
                )
            )
        return cb


    def _make_cb_preview(self, kind: str):
        """Système d'aperçu des messages bienvenue/départ."""
        _, _, embed_kind = KIND_LABELS[kind]

        async def cb(interaction: Interaction):
            cfg = self.cfg
            message = cfg.get(f"{kind}_message", "")
            fmt = cfg.get(f"{kind}_format", BienvenueFormat.EMBED.value)
            image_url = cfg.get(f"{kind}_image_url")
            rendered = render_template(message, member=self.guild.me, guild=self.guild)

            if fmt == BienvenueFormat.TEXT.value:
                await interaction.response.send_message(
                    view=build_bienvenue_view(rendered, kind=embed_kind), ephemeral=True,
                )
            else:
                # L'image personnalisée est téléchargée et recadrée : on répond d'abord (3 s max pour Discord).
                await interaction.response.defer(ephemeral=True, thinking=True)
                resolved_image = resolve_image_url(self.guild.id, image_url)
                banner = await custom_banner(resolved_image)
                embed, file = build_bienvenue_embed(rendered, kind=embed_kind, custom_image_url=resolved_image,
                                                    banner=banner)
                kwargs = {"embed": embed, "ephemeral": True}
                if file is not None:
                    kwargs["file"] = file
                await interaction.followup.send(**kwargs)
        return cb