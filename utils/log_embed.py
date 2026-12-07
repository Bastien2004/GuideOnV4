"""
utils/log_embed.py — Envoi des logs des systèmes (économie, EXP) en embed.

Un log = un embed : titre, lignes « **Champ** : valeur » en description,
couleur selon le type d'évènement, pied de page (nom du système) et date.

  - Toujours AllowedMentions.none() : les mentions s'affichent mais ne
    notifient personne.
  - Sans la permission « Intégrer des liens » dans le salon, le log part en
    texte simple (sinon Discord enverrait un message vide).
  - Ne lève jamais : un log raté ne doit pas faire échouer l'action déjà
    enregistrée (seulement un avertissement en console).
"""
from __future__ import annotations

import logging
from typing import Optional

import discord

log = logging.getLogger(__name__)

# Couleurs des logs (même code couleur pour tous les systèmes).
COLOR_ADD = discord.Colour(0x57F287)      # ajout, gain, achat validé
COLOR_REMOVE = discord.Colour(0xED4245)   # retrait, perte, suppression
COLOR_INFO = discord.Colour(0x5865F2)     # don, utilisation, information
COLOR_CONFIG = discord.Colour(0x99AAB5)   # configuration
COLOR_WARN = discord.Colour(0xFEE75C)     # à traiter / avertissement
COLOR_SHOP = discord.Colour(0xE67E22)     # boutique

DESCRIPTION_MAX = 4096
TITLE_MAX = 256


def build_log_embed(title: str, lines: list[str], *, color: discord.Colour, footer: Optional[str] = None,
                    timestamp: bool = True) -> discord.Embed:
    description = "\n".join(lines)
    if len(description) > DESCRIPTION_MAX:
        description = description[: DESCRIPTION_MAX - 1] + "…"
    embed = discord.Embed(title=title[:TITLE_MAX], description=description or None, colour=color,
                          timestamp=discord.utils.utcnow() if timestamp else None)
    if footer:
        embed.set_footer(text=footer[:2048])
    return embed


def _as_text(title: str, lines: list[str]) -> str:
    text = f"### {title}\n" + "\n".join(lines)
    return text if len(text) <= 2000 else text[:1999] + "…"


async def send_log_embed(
    guild: discord.Guild, channel_id: Optional[int], title: str, lines: list[str], *,
    color: discord.Colour = COLOR_INFO, footer: Optional[str] = None, tag: str = "LOG",
    timestamp: bool = True,
) -> bool:
    """Envoie un log dans ce salon. True si envoyé (False : pas de salon, salon introuvable, refus)."""
    if not channel_id:
        return False
    try:
        channel = guild.get_channel(channel_id)
        if channel is None or not hasattr(channel, "send"):
            log.warning("[%s] Salon de logs %s introuvable (guild=%s)", tag, channel_id, guild.id)
            return False
        me = guild.me
        if me is not None and hasattr(channel, "permissions_for") and not channel.permissions_for(me).embed_links:
            await channel.send(content=_as_text(title, lines), allowed_mentions=discord.AllowedMentions.none())
        else:
            await channel.send(embed=build_log_embed(title, lines, color=color, footer=footer, timestamp=timestamp),
                               allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException:
        log.warning("[%s] Envoi du log impossible (guild=%s, salon=%s)", tag, guild.id, channel_id)
    except Exception:
        log.exception("[%s] Erreur inattendue à l'envoi d'un log (guild=%s)", tag, guild.id)
    return False
