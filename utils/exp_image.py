"""
utils/exp_image.py — Generation de la carte de niveau EXP d'un joueur.

Utilise un fond parmi ceux deja presents dans source/ (fond_exp_1..8.webp).
Repris a l'identique de la V3 (meme mise en page, meme fond actif), seul le
stockage change (EXP lue via utils.managers.exp_manager, DB, plus JSON).
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import os
import random
from dataclasses import dataclass, field
from typing import Callable, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageFilter

from utils.managers.exp_manager import level_progress, tier_name_for_level

log = logging.getLogger(__name__)

SOURCE_PATH = os.path.join(os.path.dirname(__file__), "..", "source")
BACKGROUND_FILENAME = "fond_exp_8.webp"
CARD_SIZE = (934, 282)          # taille de fond_exp_8.webp (style classique)
AVATAR_TIMEOUT_SECONDS = 10


# ============================================================
# 🎨 Styles de carte
# ============================================================

def _classic_background() -> Image.Image:
    fond_path = os.path.join(SOURCE_PATH, BACKGROUND_FILENAME)
    if os.path.exists(fond_path):
        return Image.open(fond_path).convert("RGBA")
    log.warning("Fond EXP introuvable (%s), fond uni utilise en secours", fond_path)
    return Image.new("RGBA", CARD_SIZE, (30, 30, 50, 255))


def _vertical_gradient(size: tuple[int, int], top: tuple, bottom: tuple) -> Image.Image:
    w, h = size
    img = Image.new("RGBA", size)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)) + (255,)
        draw.line([(0, y), (w, y)], fill=color)
    return img


def _christmas_background() -> Image.Image:
    """Nuit d'hiver : dégradé bleu nuit, neige qui tombe, collines enneigées, guirlande lumineuse."""
    w, h = CARD_SIZE
    img = _vertical_gradient(CARD_SIZE, (8, 18, 48), (26, 52, 98))
    rng = random.Random(25)  # même neige à chaque carte
    snow = Image.new("RGBA", CARD_SIZE, (0, 0, 0, 0))
    sd = ImageDraw.Draw(snow)
    for _ in range(170):
        x, y, r = rng.randint(0, w), rng.randint(0, h), rng.choice((1, 1, 2, 2, 3))
        sd.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, rng.randint(120, 230)))
    # Collines enneigées en bas.
    for base, amp, phase, shade in ((h - 26, 10, 0.0, 225), (h - 12, 8, 1.7, 255)):
        pts = [(x, base - amp * math.sin(x / 70 + phase)) for x in range(0, w + 10, 10)]
        sd.polygon([(0, h)] + pts + [(w, h)], fill=(shade, shade, 255, 255))
    img = Image.alpha_composite(img, snow)
    # Guirlande en haut : fil + ampoules colorées avec halo.
    lights = Image.new("RGBA", CARD_SIZE, (0, 0, 0, 0))
    ld = ImageDraw.Draw(lights)
    wire = [(x, 14 + 9 * math.sin(x / 45)) for x in range(0, w + 6, 6)]
    ld.line(wire, fill=(30, 70, 40, 255), width=3)
    colors = [(235, 50, 60), (255, 200, 60), (60, 200, 90), (80, 160, 255)]
    for i, x in enumerate(range(20, w, 46)):
        y = 14 + 9 * math.sin(x / 45) + 9
        c = colors[i % len(colors)]
        ld.ellipse((x - 11, y - 11, x + 11, y + 11), fill=c + (70,))
        ld.ellipse((x - 5, y - 6, x + 5, y + 7), fill=c + (255,))
    glow = lights.filter(ImageFilter.GaussianBlur(2))
    img = Image.alpha_composite(img, glow)
    return Image.alpha_composite(img, lights)


def _minimal_dark_background() -> Image.Image:
    """Fond uni sombre, fin liseré d'accent à gauche."""
    img = Image.new("RGBA", CARD_SIZE, (22, 24, 30, 255))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 6, CARD_SIZE[1]), fill=(88, 101, 242, 255))
    return img


@dataclass(frozen=True)
class CardStyle:
    key: str
    label: str
    emoji: str
    description: str
    background: Callable[[], Image.Image]
    overlay_alpha: int = 90                       # voile noir derrière le texte (0 = aucun)
    avatar_border: tuple = (255, 255, 255, 255)
    tier_color: tuple = (80, 180, 255, 255)
    level_color: tuple = (210, 210, 210, 255)
    bar_track: tuple = (75, 75, 85, 255)
    bar_outline: tuple = (130, 130, 140, 255)
    bar_start: tuple = (60, 140, 255)
    bar_end: tuple = (120, 200, 255)
    extra: dict = field(default_factory=dict)


CARD_STYLES: dict[str, CardStyle] = {
    "classic": CardStyle(
        "classic", "Classique", "🏔️", "Le style d'origine de GuideOn", _classic_background,
    ),
    "christmas": CardStyle(
        "christmas", "Noël", "🎄", "Nuit enneigée et guirlande lumineuse", _christmas_background,
        overlay_alpha=70, avatar_border=(220, 40, 50, 255), tier_color=(255, 210, 90, 255),
        level_color=(235, 240, 255, 255), bar_track=(40, 55, 85, 255), bar_outline=(200, 210, 235, 255),
        bar_start=(205, 35, 45), bar_end=(230, 60, 70), extra={"candy": True},
    ),
    "minimal_dark": CardStyle(
        "minimal_dark", "Minimal sombre", "🌑", "Fond uni sombre, épuré", _minimal_dark_background,
        overlay_alpha=0, avatar_border=(88, 101, 242, 255), tier_color=(120, 160, 255, 255),
        level_color=(170, 175, 190, 255), bar_track=(40, 43, 52, 255), bar_outline=(60, 64, 75, 255),
        bar_start=(88, 101, 242), bar_end=(130, 175, 255),
    ),
}
# Style de TOUS les serveurs qui n'en ont pas choisi (ou qui ne sont pas /
# plus Gold+). Une seule ligne à changer pour revenir au Classique après
# les fêtes : les serveurs n'ont rien d'enregistré (card_style = NULL).
DEFAULT_STYLE = "christmas"


def get_style(key: Optional[str]) -> CardStyle:
    return CARD_STYLES.get(key or DEFAULT_STYLE, CARD_STYLES[DEFAULT_STYLE])


def _is_gold(guild_id: int) -> bool:
    from utils.boutique.gold_manager import is_gold
    try:
        return bool(is_gold(guild_id))
    except Exception:
        return False


def resolve_style(chosen: Optional[str], guild_id: int) -> CardStyle:
    """Style réellement utilisé : le choix du serveur s'il est Gold+, sinon le style par défaut."""
    if chosen and chosen in CARD_STYLES and _is_gold(guild_id):
        return CARD_STYLES[chosen]
    return CARD_STYLES[DEFAULT_STYLE]

_FONT_CANDIDATES_BOLD = [
    "arialbd.ttf",
    "Arial Bold.ttf",
    "DejaVuSans-Bold.ttf",
    "LiberationSans-Bold.ttf",
    "FreeSansBold.ttf",
]
_FONT_CANDIDATES_REGULAR = [
    "arial.ttf",
    "Arial.ttf",
    "DejaVuSans.ttf",
    "LiberationSans-Regular.ttf",
    "FreeSans.ttf",
]


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Charge une police (police custom > polices systeme > police par defaut)."""
    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REGULAR
    custom = os.path.join(SOURCE_PATH, "cool_font.ttf")
    if os.path.exists(custom):
        try:
            return ImageFont.truetype(custom, size)
        except OSError:
            log.warning("Police custom illisible (%s), bascule sur les polices systeme", custom)

    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue

    log.warning("Aucune police TrueType disponible, bascule sur la police par defaut PIL")
    return ImageFont.load_default()


class ExpImageBuilder:
    """Construit l'image de niveau EXP (avatar + tier + barre de progression)."""

    def __init__(self, member, total_exp: int, style: Optional[str] = None):
        self.member = member
        self.total_exp = total_exp
        self.style = get_style(style)

    async def _fetch_avatar(self) -> Optional[bytes]:
        """Avatar en 256 px via discord.py (cache CDN), avec délai maximal.

        Avant : téléchargement de l'avatar en pleine taille avec aiohttp, sans
        délai maximal (jusqu'à 5 min si le CDN traîne) ni vérification de la
        réponse (une erreur 404 faisait planter le rendu). En cas d'échec :
        avatar par défaut de Discord, sinon un cercle gris (cf. _render).
        """
        candidates = []
        try:
            candidates.append(self.member.display_avatar.replace(size=256, static_format="png"))
        except Exception:
            pass
        default = getattr(self.member, "default_avatar", None)
        if default is not None:
            candidates.append(default)
        for asset in candidates:
            try:
                return await asyncio.wait_for(asset.read(), timeout=AVATAR_TIMEOUT_SECONDS)
            except Exception:
                log.warning("[EXP] Avatar indisponible pour %s, essai suivant", getattr(self.member, "id", "?"))
        return None

    async def build(self) -> io.BytesIO:
        """Récupère l'avatar (réseau, async) puis délègue tout le rendu PIL
        (CPU-bound, bloquant) à un thread : le reste du bot n'est jamais
        gelé pendant le rendu (asyncio.to_thread)."""
        stats = level_progress(self.total_exp)
        avatar_bytes = await self._fetch_avatar()
        return await asyncio.to_thread(self._render, avatar_bytes=avatar_bytes, stats=stats)

    def _render(self, *, avatar_bytes: Optional[bytes], stats: dict) -> io.BytesIO:
        """Rendu PIL pur (synchrone, CPU-bound) — exécuté dans un thread par
        build() ci-dessus, jamais directement dans la boucle asyncio."""
        st = self.style
        background = st.background()

        width, height = background.size

        # ── Overlay noir semi-transparent ──
        overlay = Image.new("RGBA", background.size, (0, 0, 0, 0))
        draw_overlay = ImageDraw.Draw(overlay)
        margin = int(width * 0.025)
        draw_overlay.rounded_rectangle(
            [margin, margin, width - margin, height - margin],
            radius=int(min(width, height) * 0.05),
            fill=(0, 0, 0, st.overlay_alpha),
        )
        if st.overlay_alpha:
            background = Image.alpha_composite(background, overlay)

        # ── Avatar (taille relative a la hauteur, centrage vertical) ──
        # (avatar_bytes déjà récupéré en async par build() avant d'entrer
        # dans ce thread — voir ci-dessus.)
        avatar_size = int(height * 0.62)
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA") if avatar_bytes else None
        except Exception:
            avatar = None
        if avatar is None:
            avatar = Image.new("RGBA", (avatar_size, avatar_size), (120, 125, 135, 255))
        avatar = avatar.resize((avatar_size, avatar_size), Image.Resampling.LANCZOS)

        mask = Image.new("L", avatar.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, avatar_size, avatar_size), fill=255)
        avatar.putalpha(mask)

        avatar_x = int(width * 0.07)
        avatar_y = (height - avatar_size) // 2

        border_width = 7
        contour_size = avatar_size + border_width * 2
        contour = Image.new("RGBA", (contour_size, contour_size), (0, 0, 0, 0))
        ImageDraw.Draw(contour).ellipse((0, 0, contour_size, contour_size), fill=st.avatar_border)
        background.paste(contour, (avatar_x - border_width, avatar_y - border_width), contour)
        background.paste(avatar, (avatar_x, avatar_y), avatar)

        # ── Polices ──
        font_name = _load_font(int(height * 0.175), bold=True)
        font_medium = _load_font(int(height * 0.105), bold=True)
        font_small = _load_font(int(height * 0.068), bold=False)

        draw = ImageDraw.Draw(background)
        text_x = avatar_x + avatar_size + int(width * 0.07)

        username = self.member.display_name
        tier_full = tier_name_for_level(stats["level"])
        tier_name_str = "".join(c for c in tier_full if c.isalnum() or c == " ").strip()

        progress = stats["progress_ratio"]
        exp_in_level = self.total_exp - stats["level_start_exp"]
        exp_needed = stats["next_level_exp"] - stats["level_start_exp"]

        if stats["level"] >= 200:
            exp_text = f"MAX LEVEL — {self.total_exp} EXP Total"
            progress = 1.0
        else:
            exp_text = f"{exp_in_level} / {exp_needed} EXP"

        name_h = draw.textbbox((0, 0), username, font=font_name)[3]
        tier_h = draw.textbbox((0, 0), tier_name_str, font=font_medium)[3]
        exp_h = draw.textbbox((0, 0), exp_text, font=font_small)[3]

        bar_height = int(height * 0.115)
        bar_width = int(width * 0.50)

        gap_name_tier = int(height * 0.045)
        gap_tier_exp = int(height * 0.065)
        gap_exp_bar = int(height * 0.025)

        block_height = name_h + gap_name_tier + tier_h + gap_tier_exp + exp_h + gap_exp_bar + bar_height
        block_y = (height - block_height) // 2

        pseudo_y = block_y
        tier_y = pseudo_y + name_h + gap_name_tier
        exp_y = tier_y + tier_h + gap_tier_exp
        bar_y = exp_y + exp_h + gap_exp_bar

        # ── Pseudo ──
        draw.text((text_x + 3, pseudo_y + 3), username, font=font_name, fill=(0, 0, 0, 150))
        draw.text((text_x, pseudo_y), username, font=font_name, fill=(255, 255, 255, 255))

        # ── Tier + niveau ──
        draw.text((text_x, tier_y), tier_name_str, font=font_medium, fill=st.tier_color)
        tier_width = draw.textbbox((text_x, tier_y), tier_name_str, font=font_medium)[2] - text_x
        draw.text(
            (text_x + tier_width, tier_y),
            f" — Niveau {stats['level']}",
            font=font_medium,
            fill=st.level_color,
        )

        # ── Label EXP ──
        draw.text((text_x + 2, exp_y + 2), exp_text, font=font_small, fill=(0, 0, 0, 120))
        draw.text((text_x, exp_y), exp_text, font=font_small, fill=(255, 255, 255, 255))

        # ── Barre EXP ──
        bar_img = Image.new("RGBA", (bar_width, bar_height), (0, 0, 0, 0))
        bar_draw = ImageDraw.Draw(bar_img)
        bar_radius = bar_height // 2

        bar_draw.rounded_rectangle(
            [0, 0, bar_width, bar_height],
            radius=bar_radius,
            fill=st.bar_track,
            outline=st.bar_outline,
            width=2,
        )

        filled = int((bar_width - 4) * progress)
        if filled > 0:
            fill_layer = Image.new("RGBA", (bar_width, bar_height), (0, 0, 0, 0))
            fill_draw = ImageDraw.Draw(fill_layer)
            for i in range(filled):
                t = i / max(filled, 1)
                color = tuple(int(st.bar_start[k] + (st.bar_end[k] - st.bar_start[k]) * t) for k in range(3))
                fill_draw.rectangle([2 + i, 2, 3 + i, bar_height - 2], fill=color + (255,))
            if st.extra.get("candy"):
                # Rayures blanches en biais (sucre d'orge).
                stripe = max(6, bar_height // 2)
                for x0 in range(-bar_height, filled + bar_height, stripe * 2):
                    fill_draw.polygon(
                        [(2 + x0, bar_height - 2), (2 + x0 + stripe, bar_height - 2),
                         (2 + x0 + stripe + bar_height, 2), (2 + x0 + bar_height, 2)],
                        fill=(255, 255, 255, 235),
                    )
                fill_draw.rectangle([2 + filled, 0, bar_width, bar_height], fill=(0, 0, 0, 0))

            pill_mask = Image.new("L", (bar_width, bar_height), 0)
            ImageDraw.Draw(pill_mask).rounded_rectangle(
                [0, 0, bar_width, bar_height], radius=bar_radius, fill=255,
            )
            fill_layer.putalpha(ImageChops.multiply(fill_layer.getchannel("A"), pill_mask))

            bar_img = Image.alpha_composite(bar_img, fill_layer)

        background.paste(bar_img, (text_x, bar_y), bar_img)

        buffer = io.BytesIO()
        background.save(buffer, format="PNG")
        buffer.seek(0)
        return buffer