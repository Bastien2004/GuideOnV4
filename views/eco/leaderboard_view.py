"""
views/eco/leaderboard_view.py — Classement paginé /eco leaderboard.

Le message est public : il doit être envoyé avec
AllowedMentions.none() (cf. cogs/eco/eco_leaderboard.py) pour que les
mentions s'affichent sans notifier personne. Les changements de page
sont des modifications du message, qui ne notifient jamais.
"""

from __future__ import annotations

from typing import Optional

import discord
from discord.ui import Container, Separator, TextDisplay

from utils.managers.eco_manager import DEFAULT_CONFIG, money
from views._components.paginated_view import PaginatedView
from views.eco.eco_style import eco_container

# ============================================================
# 😂 Emojis
# ============================================================

EMOJI_TROPHEE = "<:trophee:1578807110882558122>"


MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def competition_ranks(entries: list[tuple[int, dict]]) -> list[int]:
    """Rangs avec ex aequo (1, 2, 2, 4) pour une liste déjà triée par solde décroissant."""
    ranks: list[int] = []
    for i, (_, data) in enumerate(entries):
        if i and data["balance"] == entries[i - 1][1]["balance"]:
            ranks.append(ranks[-1])
        else:
            ranks.append(i + 1)
    return ranks


class EcoLeaderboardView(PaginatedView):
    """Classement paginé des soldes d'un serveur."""

    def __init__(self, entries: list[tuple[int, dict]], *, guild: discord.Guild, owner_id: int,
                 per_page: int = 10, cfg: Optional[dict] = None):

        ranks = competition_ranks(entries)
        items_with_rank = [(ranks[i], uid, data) for i, (uid, data) in enumerate(entries)]
        self.guild = guild
        self.cfg = cfg or DEFAULT_CONFIG
        super().__init__(items_with_rank, per_page=per_page, owner_id=owner_id)

    def build_page_container(self, page_items: list) -> Container:
        container = eco_container()

        container.add_item(TextDisplay(f"# {EMOJI_TROPHEE} Classement · {self.cfg['currency_name']}"))
        container.add_item(Separator())

        if not page_items:
            container.add_item(TextDisplay(
                "-# 🐦 Aucun membre n'a encore de solde sur ce serveur."
            ))
            return container

        lines: list[str] = []
        for rank, user_id, data in page_items:
            member = self.guild.get_member(user_id)
            display = f"{member.mention} (`{user_id}`)" if member else f"`utilisateur {user_id}`"
            prefix = MEDALS.get(rank, f"**#{rank}**")
            lines.append(f"{prefix} {display} — **{money(data['balance'], self.cfg)}**")

        container.add_item(TextDisplay("\n".join(lines)))
        return container


# ======================================================
# ====== COMPAT COMMANDE : build_leaderboard_view ======
# ======================================================

def build_leaderboard_view(entries: list[tuple[int, dict]], guild: discord.Guild,
    owner_id: int, per_page: int = 10, cfg: Optional[dict] = None) -> EcoLeaderboardView:
    return EcoLeaderboardView(entries, guild=guild, owner_id=owner_id, per_page=per_page, cfg=cfg)
