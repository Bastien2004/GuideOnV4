"""
utils/system_colors.py — Couleur de la barre latérale de chaque système.

Chaque interface (Container) d'un système porte sa couleur : on reconnaît
d'un coup d'œil l'économie, les giveaways, la modération… Pour changer la
couleur d'un système, il suffit de modifier SYSTEM_COLORS.

Restent sans couleur : les messages communs (erreur, succès, info) de
utils/container_universel (sauf l'économie, cf. views/eco/eco_style.py),
les composants partagés de views/_components, les messages de bienvenue
eux-mêmes et les annonces Medialink (couleur réglable par serveur).
"""
from __future__ import annotations

import discord
from discord.ui import Container

SYSTEM_COLORS: dict[str, int] = {
    "eco": 0x57F287,        # 💰 Économie — vert
    "invite": 0x3498DB,     # 📨 Invitations — bleu
    "giveaway": 0xFEE75C,   # 🎉 Giveaway — jaune
    "exp": 0x9B59B6,        # ✨ Expérience — violet
    "mod": 0xED4245,        # 🛡️ Modération (sanctions, logs, automod) — rouge
    "ticket": 0x1ABC9C,     # 🎫 Tickets — turquoise
    "config": 0xE67E22,     # ⚙️ /config : bienvenue, auto-rôle, rôles réaction, role all, join to create, auto-fil — orange
    "birthday": 0xEB459E,   # 🎂 Anniversaires — rose
    "medialink": 0x00BCD4,  # 📺 Medialink — cyan
    "utils": 0x5865F2,      # 🧰 Utilitaires : info, ping, user, wiki, timestamp, report, rappels, QR — blurple
    "dev": 0x99AAB5,        # 🛠️ Développeurs — gris
    "ng": 0xC27C0E,         # 🌍 NationsGlory + NG Staff — bronze
    "partner": 0xE91E63,    # 🤝 Serveurs partenaires (Alpha, Delta, Iris) — framboise
    "premium": 0xD4AF37,    # ✨ Gold+ / VIP (messages de la boutique GuideOn) — doré
}


def colour(system: str) -> discord.Colour:
    return discord.Colour(SYSTEM_COLORS[system])


def system_container(system: str, *children, **kwargs) -> Container:
    """Container() avec la barre de couleur du système."""
    kwargs.setdefault("accent_colour", colour(system))
    return Container(*children, **kwargs)
