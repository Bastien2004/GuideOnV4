"""
utils/invite_rewards.py — Rôle-récompense du système d'invitations.

Ajouté le 2026-12-01 (audit invitations, n°6). Avant, le rôle n'était
attribué qu'à l'arrivée d'un membre invité, jamais retiré, jamais attribué
après un bonus manuel, et aucun contrôle n'empêchait de choisir un rôle
portant des permissions de modération/administration.

Désormais, le rôle SUIT le total : `sync_reward_role()` est appelée après
chaque modification du total d'un membre (arrivée, départ pénalisé,
ajustement manuel, reset d'un membre) — attribué si total >= seuil, retiré
sinon. `revoke_reward_role_from_all()` sert au reset complet du classement.
Partagé par le listener et les vues (gestion, config).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

import discord

log = logging.getLogger(__name__)

# Permissions qu'un rôle-récompense ne doit jamais porter : il est obtenu
# automatiquement à partir d'un compteur, donc il ne doit donner aucun
# pouvoir sur le serveur ou sur les autres membres.
DANGEROUS_PERMISSIONS: dict[str, str] = {
    "administrator": "Administrateur",
    "manage_guild": "Gérer le serveur",
    "manage_roles": "Gérer les rôles",
    "manage_channels": "Gérer les salons",
    "manage_webhooks": "Gérer les webhooks",
    "manage_messages": "Gérer les messages",
    "manage_nicknames": "Gérer les pseudos",
    "manage_expressions": "Gérer les expressions",
    "ban_members": "Bannir des membres",
    "kick_members": "Expulser des membres",
    "moderate_members": "Exclure temporairement des membres",
    "mention_everyone": "Mentionner @everyone",
    "view_audit_log": "Voir les logs du serveur",
}

# Pause entre deux retraits lors d'un reset complet (étale les requêtes,
# discord.py gère de toute façon les 429 restants).
REVOKE_ALL_DELAY_SECONDS = 0.5


def dangerous_permissions(role: discord.Role) -> list[str]:
    """Libellés des permissions dangereuses portées par le rôle (vide si aucune)."""
    perms = role.permissions
    return [label for attr, label in DANGEROUS_PERMISSIONS.items() if getattr(perms, attr, False)]


def reward_role_problem(guild: discord.Guild, role: Optional[discord.Role]) -> Optional[str]:
    """Raison pour laquelle ce rôle ne peut pas servir de rôle-récompense (None si OK)."""
    if role is None:
        return "Rôle introuvable."
    if role.is_default():
        return "Le rôle **everyone** ne peut pas être utilisé."
    if role.managed:
        return "Ce rôle est **géré** par une intégration et ne peut pas être attribué."
    me = guild.me
    if me is not None and role >= me.top_role:
        return (
            f"Je ne peux pas attribuer {role.mention} : son rang est "
            f"**supérieur ou égal** au mien.\n-# Placez mon rôle plus haut dans la hiérarchie."
        )
    dangerous = dangerous_permissions(role)
    if dangerous:
        return (
            f"{role.mention} donne des permissions sensibles ({', '.join(dangerous)}).\n"
            f"-# Un rôle-récompense s'obtient automatiquement avec un compteur : "
            f"choisissez un rôle sans permission de modération ou d'administration."
        )
    return None


def _usable_reward_role(guild: discord.Guild, cfg: dict) -> Optional[discord.Role]:
    role_id = cfg.get("reward_role_id")
    if role_id is None:
        return None
    role = guild.get_role(role_id)
    problem = reward_role_problem(guild, role)
    if problem is not None:
        if role is not None:
            log.warning(
                "[Invite] Rôle-récompense %s inutilisable (guild=%s) : %s",
                role_id, guild.id, problem.splitlines()[0],
            )
        return None
    return role


async def sync_reward_role(guild: discord.Guild, user_id: int, total: int, cfg: dict) -> Optional[str]:
    """Aligne le rôle-récompense d'un membre sur son total.

    Renvoie "added", "removed" ou None (rien à faire / impossible).
    """
    threshold = cfg.get("reward_threshold", 10)
    if threshold is None or threshold <= 0:
        return None
    role = _usable_reward_role(guild, cfg)
    if role is None:
        return None
    member = guild.get_member(user_id)
    if member is None or member.bot:
        return None

    has_role = role in member.roles
    should_have = total >= threshold
    try:
        if should_have and not has_role:
            await member.add_roles(role, reason=f"Récompense d'invitations ({total}/{threshold})")
            log.info("[Invite] Rôle-récompense attribué à %s (guild=%s, total=%d)", user_id, guild.id, total)
            return "added"
        if not should_have and has_role:
            await member.remove_roles(role, reason=f"Invitations sous le seuil ({total}/{threshold})")
            log.info("[Invite] Rôle-récompense retiré à %s (guild=%s, total=%d)", user_id, guild.id, total)
            return "removed"
    except discord.Forbidden:
        log.warning("[Invite] Forbidden sur le rôle-récompense (guild=%s, user=%s)", guild.id, user_id)
    except discord.HTTPException:
        log.exception("[Invite] Erreur HTTP sur le rôle-récompense (guild=%s, user=%s)", guild.id, user_id)
    return None


async def revoke_reward_role_from_all(guild: discord.Guild, cfg: dict) -> int:
    """Retire le rôle-récompense à tous ceux qui l'ont (reset complet).

    Renvoie le nombre de retraits réussis. À lancer en tâche de fond : sur un
    gros serveur, l'opération peut prendre plusieurs minutes.
    """
    role = _usable_reward_role(guild, cfg)
    if role is None:
        return 0
    removed = 0
    for member in list(role.members):
        if member.bot:
            continue
        try:
            await member.remove_roles(role, reason="Réinitialisation du classement d'invitations")
            removed += 1
        except discord.Forbidden:
            log.warning("[Invite] Forbidden lors du retrait du rôle-récompense (guild=%s)", guild.id)
            break
        except discord.HTTPException:
            log.exception("[Invite] Erreur HTTP lors du retrait du rôle-récompense (guild=%s)", guild.id)
        await asyncio.sleep(REVOKE_ALL_DELAY_SECONDS)
    log.info("[Invite] Reset : rôle-récompense retiré à %d membre(s) (guild=%s)", removed, guild.id)
    return removed
