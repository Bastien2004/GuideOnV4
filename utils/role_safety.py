"""
utils/role_safety.py — Qui a le droit de faire distribuer un rôle par le bot ?

Le bot donne des rôles avec SES permissions (Gérer les rôles, rôle haut
placé). Sans contrôle, un membre qui configure un système (rôles réaction,
boutique, grades NG…) peut donc faire donner un rôle plus haut que le sien —
y compris à lui-même. Règle commune (audit de sécurité, 2026-12) :

  - le propriétaire du serveur peut tout ;
  - sinon, le rôle doit être STRICTEMENT sous le rôle le plus haut de la
    personne qui le configure (même règle que Discord pour « Gérer les
    rôles »), administrateurs compris.
"""
from __future__ import annotations

from typing import Optional

import discord


def actor_role_problem(actor, role: Optional[discord.Role]) -> Optional[str]:
    """Raison pour laquelle `actor` ne peut pas faire distribuer `role` (None si c'est permis)."""
    if role is None:
        return None
    guild = getattr(role, "guild", None) or getattr(actor, "guild", None)
    if actor is not None and guild is not None and guild.owner_id == getattr(actor, "id", None):
        return None
    top = getattr(actor, "top_role", None)
    if top is None:
        return "Impossible de vérifier ton rôle sur ce serveur."
    if role >= top:
        return (
            f"{role.mention} est **au-dessus ou au même niveau** que ton rôle le plus haut : "
            "tu ne peux pas le faire distribuer.\n"
            "-# Seul un membre plus haut placé (ou le propriétaire du serveur) peut le configurer."
        )
    return None


def assignable_role_problem(actor, role: Optional[discord.Role], *, needs_manage_roles: bool = True,
                            forbid_admin: bool = True) -> Optional[str]:
    """Contrôle complet d'un rôle que le bot donnera automatiquement (None si OK).

    needs_manage_roles : la personne doit elle-même avoir « Gérer les rôles »
    (utile quand l'accès à la configuration vient d'un grade GuideOn et non
    d'une permission Discord, ex. op NG Staff).
    forbid_admin : refuse un rôle qui donne Administrateur.
    """
    if role is None:
        return "Rôle **introuvable**."
    if role.is_default():
        return "Le rôle **@everyone** ne peut pas être utilisé."
    if role.managed:
        return "Ce rôle est **géré** par une intégration et ne peut pas être attribué."
    guild = getattr(role, "guild", None) or getattr(actor, "guild", None)
    me = guild.me if guild is not None else None
    if me is not None and role >= me.top_role:
        return (
            f"Je ne peux pas attribuer {role.mention} : il est au-dessus ou au niveau de mon rôle.\n"
            "-# Placez mon rôle plus haut dans la hiérarchie."
        )
    if forbid_admin and role.permissions.administrator:
        return f"{role.mention} donne la permission **Administrateur** : il ne peut pas être distribué par le bot."
    is_owner = actor is not None and guild is not None and guild.owner_id == getattr(actor, "id", None)
    perms = getattr(actor, "guild_permissions", None)
    if needs_manage_roles and not is_owner and not (perms and perms.manage_roles):
        return "Il te faut la permission Discord **Gérer les rôles** pour choisir ce rôle."
    return actor_role_problem(actor, role)
