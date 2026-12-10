"""
utils/mod_hierarchy.py — Vérifications de hiérarchie avant toute sanction.
"""

from __future__ import annotations

import discord


def validate_sanction_target(interaction: discord.Interaction, target: discord.Member) -> str | None:
    """Vérifie que la cible peut être sanctionnée."""

    moderator = interaction.user
    guild = interaction.guild

    if target.bot:
        return "Il est impossible de sanctionner un **bot**."

    if target.id == moderator.id:
        return "Vous ne pouvez pas vous sanctionner **vous-même**."

    if guild.owner_id is not None and target.id == guild.owner_id:
        return "Impossible de sanctionner le **propriétaire** du serveur."

    # Administrateurs compris (audit 2026-12) : seul le propriétaire du serveur
    # peut viser un membre de rang égal ou supérieur au sien. Avant, un admin
    # bas placé pouvait sanctionner un admin au-dessus de lui (le bot agit avec
    # SES permissions, Discord ne bloque donc rien).
    if not isinstance(moderator, discord.Member):
        moderator = guild.get_member(moderator.id)
    if moderator is None:
        return "Impossible de vérifier votre rôle sur ce serveur."
    if moderator.id != guild.owner_id and target.top_role >= moderator.top_role:
        return "Ce membre a un rôle **égal ou supérieur** au vôtre."

    if guild.me is not None and target.top_role >= guild.me.top_role:
        return "Permissions insuffisantes pour appliquer la sanction."

    return None


def channel_access_problem(interaction: discord.Interaction, channel) -> str | None:
    """Le modérateur doit VOIR le salon qu'il vise (clear, purge, lock, vocal).

    Le bot agit avec ses propres permissions : sans ce contrôle, un modérateur
    pouvait vider ou verrouiller un salon privé auquel il n'a pas accès.
    """
    member = interaction.user
    if not isinstance(member, discord.Member):
        member = interaction.guild.get_member(member.id) if interaction.guild else None
    if member is None or channel is None:
        return "Impossible de vérifier vos accès à ce salon."
    if not channel.permissions_for(member).view_channel:
        return "Vous n'avez **pas accès** à ce salon."
    return None
