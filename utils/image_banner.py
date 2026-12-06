"""
utils/image_banner.py — Recadre une image en bannière au format fixe.

Une image quelconque ajoutée par un admin (ex. image de la boutique) peut
être très haute : Discord l'affiche telle quelle et elle écrase
l'interface. Ici, le bot la télécharge, la recadre en bandeau fin au format
BANNER_SIZE (8:1, choix de Paul le 06/12) et l'envoie en pièce jointe
(attachment://…). Discord étire toujours l'image sur toute la largeur du
cadre : seule la hauteur se règle, via ce format.

Utilisé par : /eco shop (image Gold+), panels de tickets (image Gold+),
messages de bienvenue au format embed (image Gold+).

Sécurité / robustesse :
  - https uniquement, pas de redirection, adresses privées / locales
    refusées (le bot ne doit pas aller lire son propre réseau) ;
  - 8 Mo maximum téléchargés, 10 s maximum, 40 millions de pixels maximum ;
  - un GIF animé devient une image fixe (première image) ;
  - résultat gardé en cache 1 h par lien (pas de nouveau téléchargement à
    chaque /eco shop) ;
  - en cas d'échec, None : l'appelant affiche l'image d'origine (comportement d'avant).
"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import logging
import socket
import time
from collections import OrderedDict
from typing import Optional
from urllib.parse import urlparse

import discord

log = logging.getLogger(__name__)

BANNER_SIZE = (1600, 200)          # largeur x hauteur (8:1)
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 10
MAX_PIXELS = 40_000_000
CACHE_TTL_SECONDS = 3600
CACHE_MAX = 64
JPEG_QUALITY = 88
# Position verticale du recadrage : 0 = haut, 0.5 = centre. Un peu au-dessus du
# centre : sur une photo, les visages / le sujet sont plutôt en haut.
CROP_VERTICAL = 0.35

_cache: "OrderedDict[tuple, tuple[float, tuple[bytes, str]]]" = OrderedDict()


def _is_public_host(host: str) -> bool:
    """True si toutes les adresses du nom de domaine sont publiques."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return False
    return bool(infos)


async def fetch_image(url: str) -> Optional[bytes]:
    """Télécharge l'image (règles ci-dessus). None si impossible."""
    import aiohttp

    parsed = urlparse(url or "")
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    if not await asyncio.to_thread(_is_public_host, parsed.hostname):
        log.warning("[IMAGE] Hôte refusé (adresse non publique) : %s", parsed.hostname)
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status != 200:
                    return None
                if resp.content_length and resp.content_length > MAX_DOWNLOAD_BYTES:
                    return None
                data = bytearray()
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    data += chunk
                    if len(data) > MAX_DOWNLOAD_BYTES:
                        return None
                return bytes(data)
    except Exception:
        log.warning("[IMAGE] Téléchargement impossible : %s", url)
        return None


def fit_banner(data: bytes, size: tuple[int, int] = BANNER_SIZE) -> tuple[bytes, str]:
    """Recadre au centre et redimensionne au format `size`. Renvoie (octets, extension).

    Lève une exception si ce n'est pas une image lisible.
    """
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as img:
        if img.width * img.height > MAX_PIXELS:
            raise ValueError("image trop grande")
        img.seek(0)
        frame = (ImageOps.exif_transpose(img) or img).convert("RGBA")
    fitted = ImageOps.fit(frame, size, method=Image.LANCZOS, centering=(0.5, CROP_VERTICAL))
    out = io.BytesIO()
    has_alpha = fitted.getchannel("A").getextrema()[0] < 255
    if has_alpha:
        fitted.save(out, "PNG", optimize=True)
        return out.getvalue(), "png"
    fitted.convert("RGB").save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue(), "jpg"


async def banner_from_url(url: str, size: tuple[int, int] = BANNER_SIZE) -> Optional[tuple[bytes, str]]:
    """Bannière recadrée (en cache 1 h), ou None si l'image n'a pas pu être traitée."""
    key = (url, size)
    now = time.monotonic()
    cached = _cache.get(key)
    if cached is not None and now - cached[0] < CACHE_TTL_SECONDS:
        _cache.move_to_end(key)
        return cached[1]
    data = await fetch_image(url)
    if data is None:
        return None
    try:
        result = await asyncio.to_thread(fit_banner, data, size)
    except Exception:
        log.warning("[IMAGE] Image illisible : %s", url)
        return None
    _cache[key] = (now, result)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)
    return result


def banner_file(banner: tuple[bytes, str], stem: str) -> discord.File:
    """Pièce jointe à envoyer avec le message (nouvel objet à chaque envoi)."""
    data, ext = banner
    return discord.File(io.BytesIO(data), filename=f"{stem}.{ext}")
