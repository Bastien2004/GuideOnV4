"""
utils/autorole_logic.py — Logique commune de l'auto-rôle.

Utilisée par l'arrivée d'un membre (cogs/events/autorole_listener.py), le
rattrapage au démarrage, l'interface /config autorole (avertissements) et
le script one-shot scripts/fix_autorole_missing.py.

  - autorole_role_problem() : pourquoi un rôle ne peut pas (ou ne doit pas)
    être donné automatiquement : supprimé, @everyone, géré par Discord ou une
    intégration (Booster, rôle de bot…), au-dessus du bot, ou porteur de
    permissions sensibles (administrateur, bannir, gérer les rôles…) ;
  - configured_roles() : les rôles réellement attribuables d'une config, en
    respectant Gold+ pour le 3e emplacement ;
  - apply_autoroles() : donne à un membre les rôles qui lui manquent, en UNE
    seule requête (avant : une requête par rôle, et la première erreur
    empêchait d'attribuer les suivants).
"""
from __future__ import annotations

import logging
from typing import Optional

import discord

log = logging.getLogger(__name__)

# Emplacements de rôles : (clé de config, réservé Gold+).
SLOTS = (("role_id_1", False), ("role_id_2", False), ("role_id_3", True))


def autorole_role_problem(guild: discord.Guild, role: Optional[discord.Role]) -> Optional[str]:
    """Raison pour laquelle ce rôle ne peut pas être un rôle automatique (None si OK)."""
    from utils.invite_rewards import dangerous_permissions

    if role is None:
        return "Rôle **supprimé** ou introuvable."
    if role.is_default():
        return "Le rôle **@everyone** ne peut pas être utilisé."
    if role.managed:
        return "Ce rôle est **géré** par Discord ou une intégration (Booster, rôle de bot…) : il ne peut pas être donné."
    me = guild.me
    if me is not None and role >= me.top_role:
        return (
            f"{role.mention} est **au-dessus ou au niveau** de mon rôle.\n"
            "-# Placez mon rôle plus haut dans la hiérarchie."
        )
    if me is not None and not me.guild_permissions.manage_roles:
        return "Il me manque la permission **Gérer les rôles**."
    dangerous = dangerous_permissions(role)
    if dangerous:
        return (
            f"{role.mention} donne des permissions sensibles ({', '.join(dangerous)}).\n"
            "-# Il serait donné à **tous** les nouveaux membres, raiders compris."
        )
    return None


def _is_gold(guild_id: int) -> bool:
    from utils.boutique.gold_manager import is_gold
    try:
        return bool(is_gold(guild_id))
    except Exception:
        return False


def configured_roles(guild: discord.Guild, cfg: dict) -> tuple[list[discord.Role], dict[str, str]]:
    """(rôles attribuables, {clé: raison} des emplacements ignorés).

    Le 3e emplacement n'est utilisé que si le serveur est toujours Gold+.
    """
    roles: list[discord.Role] = []
    skipped: dict[str, str] = {}
    gold: Optional[bool] = None
    for key, gold_only in SLOTS:
        role_id = cfg.get(key)
        if not role_id:
            continue
        if gold_only:
            if gold is None:
                gold = _is_gold(guild.id)
            if not gold:
                skipped[key] = "Emplacement réservé aux serveurs **Gold+**."
                continue
        role = guild.get_role(role_id)
        problem = autorole_role_problem(guild, role)
        if problem:
            skipped[key] = problem
            continue
        if role not in roles:
            roles.append(role)
    return roles, skipped


async def apply_autoroles(member: discord.Member, roles: list[discord.Role], *, reason: str) -> list[discord.Role]:
    """Donne au membre les rôles qu'il n'a pas encore (une seule requête). Renvoie ceux ajoutés.

    Lève discord.HTTPException si Discord refuse (à l'appelant de journaliser).
    """
    missing = [r for r in roles if r not in member.roles]
    if missing:
        await member.add_roles(*missing, reason=reason, atomic=False)
    return missing
