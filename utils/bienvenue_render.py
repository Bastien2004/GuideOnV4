"""
utils/bienvenue_render.py — Création des messages de bienvenue/départ.
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

import discord
from discord.ui import Container, LayoutView, Separator, TextDisplay

from utils.boutique.gold_manager import is_gold

WELCOME_IMAGE_PATH = os.path.join("source", "bvn_bot.webp")
WELCOME_IMAGE_FILENAME = "bvn_bot.webp"

_EMBED_COLOR = discord.Color.blurple()
_IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
_CDN_HOSTS = ("cdn.discordapp.com", "media.discordapp.net", "imgur.com", "i.imgur.com")


# ============================================================
# 🔩 Fonctions utilitaires
# ============================================================

def is_valid_image_url(url: str) -> bool:
    """Valide une URL d'image : HTTPS, et soit un lien Discord/Imgur, soit un
    chemin qui finit par .png/.jpg/.jpeg/.gif/.webp.

    Le nom de domaine est lu correctement (avant : « imgur.com » n'importe où
    dans l'URL suffisait, ex. https://site-quelconque/?imgur.com).
    """
    if not url or any(c.isspace() for c in url):
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False
    if host in _CDN_HOSTS:
        return True
    return parsed.path.lower().endswith(_IMG_EXT)


_DISCORD_WEB_HOSTS = ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com")

IMAGE_URL_HELP = (
    "-# Sur Discord : ouvrez l'image, **clic droit → Copier le lien** "
    "(sur mobile : appui long → Copier le lien du média).\n"
    "-# Conseil : un lien Imgur (`https://i.imgur.com/...`) n'expire jamais, "
    "contrairement aux liens de pièces jointes Discord."
)


def is_discord_message_link(url: str) -> bool:
    """Lien vers un MESSAGE Discord (discord.com/channels/...), pas vers l'image."""
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in _DISCORD_WEB_HOSTS and parsed.path.startswith("/channels/")


def image_url_error(url: str) -> str | None:
    """None si l'URL d'image est valide, sinon un message d'erreur clair
    (français, markdown Discord) qui explique QUOI corriger."""
    url = (url or "").strip()
    if is_valid_image_url(url):
        return None
    if not url:
        return "Lien **vide** : collez le lien d'une image."
    if is_discord_message_link(url):
        return ("Ce lien pointe vers un **message** Discord, pas vers l'image.\n"
                + IMAGE_URL_HELP)
    if any(c.isspace() for c in url):
        return "Le lien contient des **espaces** : collez uniquement le lien de l'image."
    if url.lower().startswith("http://"):
        return "Le lien doit commencer par **https://** (et non http://)."
    return ("Lien **invalide** : il faut un lien **https** vers une image "
            "(Discord, Imgur, ou qui finit par .png, .jpg, .jpeg, .gif, .webp).\n"
            + IMAGE_URL_HELP)


def _safe(text: str) -> str:
    """Texte venant d'un membre (pseudo) ou du serveur : markdown et mentions neutralisés."""
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text or ""))


def render_template(template: str, *, member: discord.Member, guild: discord.Guild) -> str:
    """Remplace les variables du message.

    Les pseudos et le nom du serveur sont ÉCHAPPÉS : un membre qui s'appelle
    « @everyone » ou « **…** » ne peut ni pinger ni casser la mise en forme.
    Remplacement en une seule passe : un pseudo qui contient « {mention} »
    n'est pas remplacé à son tour.
    """
    values = {
        "{user}": _safe(member.display_name),
        "{display_name}": _safe(member.display_name),
        "{username}": _safe(getattr(member, "name", member.display_name)),
        "{mention}": member.mention,
        "{id}": str(member.id),
        "{member_created_at}": member.created_at.strftime("%d/%m/%Y"),
        "{server}": _safe(guild.name),
        "{member_count}": str(guild.member_count or 0),
        "{guild_created_at}": guild.created_at.strftime("%d/%m/%Y"),
    }
    pattern = re.compile("|".join(re.escape(k) for k in values))
    return pattern.sub(lambda m: values[m.group(0)], template or "")


def announcement_mentions(member: discord.abc.Snowflake, *, arrival: bool) -> discord.AllowedMentions:
    """Seul le nouveau membre peut être notifié (arrivée). Jamais @everyone ni
    les rôles, même s'ils sont écrits dans le message ; personne au départ."""
    return discord.AllowedMentions(everyone=False, roles=False, users=[member] if arrival else False)


def resolve_image_url(guild_id: int, custom_url: str | None) -> str | None:
    """Renvoie l'URL le l'image personnalisée si le serveur est Gold+."""
    if custom_url and is_gold(guild_id):
        return custom_url
    return None


def build_bienvenue_embed(rendered: str, *, kind: str, custom_image_url: str | None = None,
                          default_image: bool = True) -> tuple[discord.Embed, discord.File | None]:
    """Construit la version embed d'arrivée/départ.

    default_image=False : pas d'image par défaut (le bot n'a pas la permission
    « Joindre des fichiers » dans le salon).
    """

    title = "👋 Bienvenue" if kind == "arrivee" else "👋 Au revoir"

    embed = discord.Embed(title=title, description=rendered or "_(message vide)_", color=_EMBED_COLOR)
    embed.set_footer(text="GuideOn Studio")

    file: discord.File | None = None
    if custom_image_url:
        embed.set_image(url=custom_image_url)
    elif default_image and os.path.exists(WELCOME_IMAGE_PATH):
        file = discord.File(WELCOME_IMAGE_PATH, filename=WELCOME_IMAGE_FILENAME)
        embed.set_image(url=f"attachment://{WELCOME_IMAGE_FILENAME}")

    return embed, file


def build_bienvenue_view(rendered: str, *, kind: str) -> LayoutView:
    """Construit la version container d'arrivée/départ."""

    title = "👋 Bienvenue" if kind == "arrivee" else "👋 Au revoir"

    view = LayoutView(timeout=None)
    container = Container()
    container.add_item(TextDisplay(f"# {title}"))
    container.add_item(Separator())
    container.add_item(TextDisplay(rendered or "_(message vide)_"))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))
    view.add_item(container)
    return view