"""
utils/ng_staff_nick.py — Pseudo Discord des membres NG Staff.

Le pseudo Discord d'un staff suit la même règle que /ngstaff rank :
« <Préfixe> | <pseudo en jeu> » (ex : « Modo | Steve »), ou le pseudo seul
s'il n'a ni grade ni statut à préfixe.

Utilisé par :
  - /ngstaff edit_stafflist → Modifier → Pseudo : le renommage Discord suit
    le changement de pseudo ;
  - /ngstaff edit_stafflist → 🔄 Pseudos Discord : rattrape les « oubliés »
    (pseudo Discord qui ne correspond plus à la stafflist).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import discord

from utils.ng_rank_logic import compute_nick_prefix

log = logging.getLogger(__name__)

NICK_MAX_LENGTH = 32  # limite Discord


# ============================================================
# 🧮 Calcul du pseudo attendu
# ============================================================

def expected_nick(member_data: dict, statut_defs: list[dict]) -> str:
    """Pseudo Discord attendu pour un membre de la stafflist (même règle que rank/derank)."""
    held = {s["key"] for s in member_data.get("statuts", [])}
    secondary = {d["key"]: d["key"] in held for d in statut_defs}
    prefix = compute_nick_prefix(member_data.get("grade"), secondary, statut_defs)
    pseudo = (member_data.get("pseudo_jeu") or "").strip()
    return f"{prefix} | {pseudo}" if prefix else pseudo


def rename_blocker(guild: discord.Guild, member: discord.Member, nick: str) -> str | None:
    """Raison pour laquelle le bot ne PEUT PAS renommer ce membre (None si c'est possible)."""
    if len(nick) > NICK_MAX_LENGTH:
        return f"pseudo trop long ({len(nick)}/{NICK_MAX_LENGTH} caractères)"
    if guild.owner_id == member.id:
        return "propriétaire du serveur (Discord l'interdit)"
    me = guild.me
    if me is None or not me.guild_permissions.manage_nicknames:
        return "le bot n'a pas la permission « Gérer les pseudos »"
    if member.top_role >= me.top_role:
        return "rôle au-dessus (ou égal) de celui du bot"
    return None


async def get_guild_member(guild: discord.Guild, discord_id: int) -> discord.Member | None:
    member = guild.get_member(discord_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(discord_id)
    except (discord.NotFound, discord.HTTPException):
        return None


# ============================================================
# ✏️ Renommage
# ============================================================

@dataclass
class RenameResult:
    ok: bool                 # True : pseudo correct (renommé, ou déjà bon)
    nick: str                # pseudo visé
    changed: bool = False    # True : un renommage a réellement eu lieu
    error: str | None = None


async def rename_staff_member(member: discord.Member, nick: str, *, reason: str) -> RenameResult:
    """Applique `nick` au membre, sans lever d'exception."""
    if member.nick == nick:
        return RenameResult(ok=True, nick=nick)
    blocker = rename_blocker(member.guild, member, nick)
    if blocker:
        return RenameResult(ok=False, nick=nick, error=blocker)
    try:
        await member.edit(nick=nick, reason=reason)
    except discord.Forbidden:
        return RenameResult(ok=False, nick=nick, error="refusé par Discord (permissions)")
    except discord.HTTPException as e:
        log.warning("[NGSTAFF NICK] Renommage impossible pour %s : %s", member.id, e)
        return RenameResult(ok=False, nick=nick, error="erreur Discord")
    return RenameResult(ok=True, nick=nick, changed=True)


async def sync_staff_nick(guild: discord.Guild, member_data: dict, statut_defs: list[dict], *,
                          reason: str) -> RenameResult:
    """Met le pseudo Discord d'UN staff en accord avec la stafflist."""
    nick = expected_nick(member_data, statut_defs)
    member = await get_guild_member(guild, member_data["discord_id"])
    if member is None:
        return RenameResult(ok=False, nick=nick, error="n'est plus sur le serveur")
    return await rename_staff_member(member, nick, reason=reason)


# ============================================================
# 🔎 Recherche des « oubliés »
# ============================================================

@dataclass
class NickMismatch:
    data: dict
    member: discord.Member
    current: str | None      # pseudo Discord actuel (None = aucun pseudo de serveur)
    expected: str
    blocker: str | None      # renommage impossible, et pourquoi


async def find_nick_mismatches(guild: discord.Guild, members: list[dict],
                               statut_defs: list[dict]) -> tuple[list[NickMismatch], list[dict]]:
    """Staffs dont le pseudo Discord ne correspond pas à la stafflist.

    Retourne (décalés, absents du serveur). Les membres absents sont lus en
    cache (intent members actif) : pas d'appel API par membre.
    """
    mismatches: list[NickMismatch] = []
    absent: list[dict] = []
    for data in members:
        member = guild.get_member(data["discord_id"])
        if member is None:
            absent.append(data)
            continue
        nick = expected_nick(data, statut_defs)
        if not nick or member.nick == nick:
            continue
        mismatches.append(NickMismatch(
            data=data, member=member, current=member.nick, expected=nick,
            blocker=rename_blocker(guild, member, nick),
        ))
    return mismatches, absent
