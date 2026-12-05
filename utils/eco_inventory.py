"""
utils/eco_inventory.py — Effets Discord des articles offerts ou retirés.

Utilisé par /eco inv_admin (ajout / retrait / reset d'inventaire) et
/eco drop (article gagné) :

  - give_granted_role() : après eco_shop_manager.grant_item(), donne le rôle
    d'un article rôle / rôle temporaire. Si Discord refuse (ou que le rôle
    n'est plus vendable), l'ajout est annulé et la raison est renvoyée ;
  - remove_items_roles() : après un retrait / reset, retire les rôles que
    plus aucun autre élément actif de l'inventaire ne donne.
"""
from __future__ import annotations

import logging
from typing import Optional

import discord

from utils.managers.eco_shop_manager import revoke_purchase, role_still_owed, shop_role_problem

log = logging.getLogger(__name__)


async def give_granted_role(guild: discord.Guild, member: discord.Member, purchase: dict, *, reason: str) -> Optional[str]:
    """Donne le rôle de l'élément ajouté. Renvoie None si OK, sinon la raison (l'ajout est annulé)."""
    role_id = purchase.get("role_id")
    if purchase.get("item_type") not in ("role", "temp_role") or not role_id:
        return None
    role = guild.get_role(role_id)
    problem = shop_role_problem(guild, role)
    if problem is None:
        try:
            await member.add_roles(role, reason=reason)
            return None
        except discord.HTTPException:
            problem = "Discord a refusé l'attribution du rôle."
    await revoke_purchase(guild.id, purchase["id"], reason="role_failed")
    return problem


async def remove_items_roles(guild: discord.Guild, user_id: int, purchases: list[dict], *, reason: str) -> list[int]:
    """Retire les rôles des éléments retirés, sauf s'ils sont encore dus par un autre élément.

    Renvoie les IDs des rôles que Discord a refusé de retirer.
    """
    member = guild.get_member(user_id)
    if member is None:
        return []
    failed: list[int] = []
    done: set[int] = set()
    for p in purchases:
        role_id = p.get("role_id")
        if p.get("item_type") not in ("role", "temp_role") or not role_id or role_id in done:
            continue
        done.add(role_id)
        role = guild.get_role(role_id)
        if role is None or role not in member.roles:
            continue
        if await role_still_owed(guild.id, user_id, role_id, exclude_id=p["id"]):
            continue
        try:
            await member.remove_roles(role, reason=reason)
        except discord.HTTPException:
            failed.append(role_id)
            log.warning("[ECO_INV] Retrait du rôle %s impossible (guild=%s, user=%s)", role_id, guild.id, user_id)
    return failed
