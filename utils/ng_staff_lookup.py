"""
utils/ng_staff_lookup.py — Retrouver un membre du staff NG, même s'il a quitté le Discord.

Un paramètre `discord.Member` refuse toute personne partie ou bannie du
serveur. Ici on cherche d'abord dans la STAFFLIST (pseudo en jeu, mention ou
ID), puis on regarde si la personne est encore sur le Discord.
"""
from __future__ import annotations

import re

import discord
from discord import app_commands

from utils.db.models.staff_grades import GRADE_LABELS

_ID_OR_MENTION = re.compile(r"(?:<@!?)?([0-9]{15,20})>?")


def parse_discord_id(text: str) -> int | None:
    """ID contenu dans « 123… » ou « <@123…> », sinon None."""
    match = _ID_OR_MENTION.fullmatch(text.strip())
    return int(match[1]) if match else None


def has_left(guild: discord.Guild, discord_id: int) -> bool:
    """True si la personne n'est plus sur le Discord (cache seulement, pour l'affichage).

    Tant que la liste des membres n'est pas chargée, on ne sait pas : False.
    """
    return bool(guild.chunked) and guild.get_member(discord_id) is None


async def resolve_member(guild: discord.Guild, discord_id: int) -> discord.Member | None:
    """Le membre, ou None s'il a VRAIMENT quitté le serveur (parti, expulsé, banni).

    Lève discord.HTTPException si Discord ne répond pas : « je ne sais pas »
    ne doit pas être pris pour « il est parti ».
    """
    member = guild.get_member(discord_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(discord_id)
    except discord.NotFound:
        return None


def _names(data: dict, guild: discord.Guild) -> list[str]:
    names = [data["pseudo_jeu"], data.get("pseudo_jeu_builder") or ""]
    names += [s.get("second_pseudo") or "" for s in data.get("statuts", [])]
    member = guild.get_member(data["discord_id"])
    if member is not None:
        names += [member.name, member.display_name]
    return [n.casefold() for n in names if n]


def find_by_name(members: list[dict], guild: discord.Guild, text: str) -> list[dict]:
    """Staffs dont le pseudo en jeu (sinon le nom Discord) est exactement `text`."""
    wanted = text.strip().lstrip("@").casefold()
    if not wanted:
        return []
    exact = [m for m in members if m["pseudo_jeu"].casefold() == wanted]
    return exact or [m for m in members if wanted in _names(m, guild)]


def staff_choices(members: list[dict], guild: discord.Guild, current: str) -> list[app_commands.Choice[str]]:
    """Autocomplétion : la stafflist, ceux qui ont quitté le Discord en premier."""
    wanted = current.strip().lstrip("@").casefold()
    discord_id = parse_discord_id(current)
    found = [
        m for m in members
        if not wanted or m["discord_id"] == discord_id or any(wanted in n for n in _names(m, guild))
    ]
    found.sort(key=lambda m: not has_left(guild, m["discord_id"]))      # tri stable : l'ordre des grades est gardé
    choices = []
    for m in found[:25]:
        grade = m["grade"]
        label = GRADE_LABELS.get(grade, grade) if grade else ", ".join(s["label"] for s in m.get("statuts", []))
        name = m["pseudo_jeu"] + (f" — {label}" if label else "")
        if has_left(guild, m["discord_id"]):
            name = f"⚠️ {name} (plus sur le Discord)"
        choices.append(app_commands.Choice(name=name[:100], value=str(m["discord_id"])))
    return choices
