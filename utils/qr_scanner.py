"""
utils/qr_scanner.py — Décodage de QR codes à partir d'une image.
"""

from __future__ import annotations

import logging
from typing import Optional

import asyncio
import io

import cv2
import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

# Garde-fous (audit 2026-12) : une petite image (quelques Ko) peut annoncer
# des dimensions énormes (« bombe de décompression ») et faire exploser la
# mémoire au décodage ; et le décodage, lent, bloquait tout le bot.
MAX_PIXELS = 4096 * 4096          # ~16,7 Mpx (une photo de téléphone en fait ~12)
DECODE_TIMEOUT_SECONDS = 15
_decode_slots = asyncio.Semaphore(2)  # 2 décodages en parallèle au maximum


class ImageTooLargeError(ValueError):
    """Dimensions de l'image au-delà de MAX_PIXELS."""


def image_dimensions(image_bytes: bytes) -> Optional[tuple[int, int]]:
    """(largeur, hauteur) lues dans l'en-tête, SANS décoder l'image. None si illisible."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as im:
            return im.size
    except Image.DecompressionBombError:
        # Pillow refuse déjà d'ouvrir l'image (dimensions démesurées) : on la
        # signale comme trop grande plutôt qu'illisible.
        return (MAX_PIXELS + 1, 1)
    except Exception:
        return None


async def decode_qr_image_async(image_bytes: bytes) -> Optional[str]:
    """Version sûre pour le bot : dimensions vérifiées, décodage hors de la
    boucle principale (thread), 2 à la fois maximum, temps limité.

    Lève ImageTooLargeError si l'image est trop grande, asyncio.TimeoutError
    si le décodage dépasse DECODE_TIMEOUT_SECONDS.
    """
    size = image_dimensions(image_bytes)
    if size is None:
        return None
    if size[0] * size[1] > MAX_PIXELS:
        raise ImageTooLargeError(f"{size[0]}x{size[1]}")
    async with _decode_slots:
        return await asyncio.wait_for(asyncio.to_thread(decode_qr_image, image_bytes), DECODE_TIMEOUT_SECONDS)


def decode_qr_image(image_bytes: bytes) -> Optional[str]:
    """Décode le premier QR code trouvé dans une image."""

    if not image_bytes:
        return None

    size = image_dimensions(image_bytes)
    if size is None or size[0] * size[1] > MAX_PIXELS:
        return None

    array = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(array, cv2.IMREAD_UNCHANGED)
    if img is None:
        return None

    if len(img.shape) == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3]
        bgr = img[:, :, :3]
        bg = np.ones_like(bgr, dtype=np.uint8) * 255
        alpha_factor = alpha[:, :, np.newaxis] / 255.0
        img = (bgr * alpha_factor + bg * (1 - alpha_factor)).astype(np.uint8)

    detector = cv2.QRCodeDetector()

    contenu, _, _ = detector.detectAndDecode(img)
    if contenu:
        return contenu

    height, width = img.shape[:2]
    if max(height, width) > 1024:
        scale = 1024 / max(height, width)
        resized = cv2.resize(img, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)
        contenu, _, _ = detector.detectAndDecode(resized)
        if contenu:
            return contenu

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    contenu, _, _ = detector.detectAndDecode(gray)
    if contenu:
        return contenu

    thresh = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 51, 10)
    contenu, _, _ = detector.detectAndDecode(thresh)

    return contenu if contenu else None