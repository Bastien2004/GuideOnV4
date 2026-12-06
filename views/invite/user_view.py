"""
views/invite/user_view.py — Affichage /invite user [membre].
"""

from __future__ import annotations

from typing import Optional

import discord
from discord.ui import LayoutView, Separator, TextDisplay
from utils.system_colors import system_container


# ============================================================
#  Fonction principale de construction
# ============================================================

def build_user_stats_view(
    target: discord.abc.User, stats: dict, link: Optional[dict], guild: discord.Guild,
    enabled: bool = True,
) -> LayoutView:
    """Construit l'interface de l'utilisateur."""

    view = LayoutView(timeout=None)
    container = system_container("invite")

    container.add_item(TextDisplay(
        f"# <:Up:1547703175061180607> Invitations {target.display_name}"
    ))
    container.add_item(Separator())

    if not enabled:
        container.add_item(TextDisplay(
            "-# ⚠️ Le suivi des invitations est **désactivé** sur ce serveur : ces chiffres ne bougent plus."
        ))
        container.add_item(Separator())

    container.add_item(TextDisplay(
        "### <:Stat:1547703142466982039> __Compteurs__ :\n"
        f"➤ Régulières : **{stats['regular']}**\n"
        f"➤ Fausses : **{stats['fake']}** *(non comptées)*\n"
        f"➤ Bonus : **{stats['bonus']}**\n"
        f"➤ Parties : **{stats['left']}**"
    ))
    container.add_item(Separator())

    container.add_item(TextDisplay(
        f"### <:AI:1547703102273093633> __Score total__ :\n **{stats['total']}** invitation"
        f"{'s' if stats['total'] != 1 and stats['total'] != -1 else ''}"
    ))
    container.add_item(Separator())

    if link is None:
        if guild.me is not None and not guild.me.guild_permissions.manage_guild:
            invited_by = ("-# <:erreur:1495443907281031359> Suivi impossible (permission manquante).")
        else:
            invited_by = "-# <:annuler:1495444256754761979> Aucun suivi d'arrivée pour ce membre."

    else:
        inviter_id = link.get("inviter_id")
        if inviter_id is None:
            invited_by = "-# <:annuler:1495444256754761979> Inviteur inconnu ..."
        else:
            inviter = guild.get_member(inviter_id)
            inviter_txt = f"@{inviter.display_name}" if inviter else f"`utilisateur {inviter_id}`"
            extras = []
            if link.get("is_fake"):
                extras.append("compte considéré comme récent")
            # Présence réelle (avant : basé sur counted_left, qui ne valait
            # True que pour un départ pénalisé < 24h — audit 2026-12-01 n°11).
            if guild.get_member(target.id) is None:
                extras.append("a quitté le serveur")
            suffix = f" *( {', '.join(extras)} )*" if extras else ""
            invited_by = f"-# <:valider:1495444292867723284> Invité par {inviter_txt}{suffix}"

    container.add_item(TextDisplay(f"### <:lien:1552027533032034394> __Origine du membre__ :\n{invited_by}"))
    container.add_item(Separator())
    container.add_item(TextDisplay("-# GuideOn Studio"))

    view.add_item(container)
    return view


# ============================================================
# 🧭 Class de commande
# ============================================================

class InviteUserView:
    @classmethod
    def create(
        cls, target: discord.abc.User, stats: dict, link: Optional[dict], guild: discord.Guild,
        enabled: bool = True,
    ) -> LayoutView:
        return build_user_stats_view(target, stats, link, guild, enabled)