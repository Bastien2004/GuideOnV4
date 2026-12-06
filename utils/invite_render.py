"""
utils/invite_render.py — Rendu du message d'annonce "qui a invité qui" à
l'arrivée d'un membre.

2026-10-04 (Paul) : message brut (texte simple), plus de Container/LayoutView
Components V2. Avant, le rendu passait par un TextDisplay V2 — Discord ne
résout/affiche pas toujours de façon fiable une mention au premier rendu
d'un message Components V2 (c'est ce quirk qui avait motivé la ré-édition
de réparation différée dans InviteListener._repair_mention, retirée en
même temps que ce changement puisqu'un message en contenu texte brut ne
souffre pas de ce problème : une mention dans `content` est toujours
résolue/notifiée dès le premier envoi).
"""
from __future__ import annotations

import re

import discord

FALLBACK_INVITER_TEXT = "un lien inconnu (invitation vanity/externe)"

# Une seule passe sur les variables {nom} (2026-12-01, audit invitations n°7) :
# avant, une suite de str.replace() ré-interprétait les valeurs déjà
# insérées — un pseudo contenant "{inviter}" ou "{server}" était remplacé à
# son tour. Les variables inconnues sont laissées telles quelles.
_VAR_RE = re.compile(r"\{(\w+)\}")

# Variables de l'annonce "qui a invité qui" : (variable, description).
# Source unique : affichées par le bouton « Liste variables » de /invite config.
ANNOUNCE_VARIABLES = [
    ("{mention}", "Mention du membre qui a rejoint (@membre)."),
    ("{user}", "Nom affiché du membre (comme {display_name})."),
    ("{display_name}", "Nom d'affichage du membre."),
    ("{id}", "ID Discord du membre."),
    ("{account_age}", "Ancienneté du compte Discord du membre (ex : « il y a 3 ans »)."),
    ("{inviter}", "Mention de la personne qui a invité (ou « un lien inconnu »)."),
    ("{nombre_invite}", "Nombre total d'invitations de l'inviteur, ce membre compris."),
    ("{server}", "Nom du serveur."),
    ("{member_count}", "Nombre de membres du serveur."),
]


def _safe(text: str) -> str:
    """Neutralise mentions (@everyone, <@id>, <@&id>...) et mise en forme
    Markdown d'un texte libre (pseudo, nom du serveur)."""
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text or ""))


def render_announce_template(
    template: str, *, member: discord.Member, inviter_id: int | None, guild: discord.Guild,
    inviter_total: int = 0,
) -> str:
    """Remplace les variables du template d'annonce d'invitation.

    Reprend les variables communes de utils.bienvenue_render.render_template
    ({user}/{mention}/{server}/{member_count}...) et ajoute {inviter}, propre
    à cette annonce. `inviter_id` n'est jamais re-résolu ici via un nouvel
    appel API (pas de guild.invites()/fetch_member) : c'est celui déjà
    déterminé par InviteListener.on_member_join au moment du join, pour ne
    jamais ajouter de requête Discord supplémentaire sur cette voie chaude.

    2026-10-05 (Paul) : {nombre_invite} — nombre total d'invitations de
    l'inviteur APRÈS ce join. Même logique que `inviter_id` : c'est le total
    déjà calculé par record_join() au moment du join (InviteListener.
    on_member_join), jamais recalculé ici. Vaut 0 quand il n'y a pas
    d'inviteur identifié (inviter_id is None — vanity/externe/ambigu).

    2026-12-06 (Paul) : {account_age} — ancienneté du compte Discord du
    membre qui a rejoint, en horodatage relatif Discord (<t:…:R>).

    2026-12-01 (audit n°7) : remplacement en une seule passe, et pseudo /
    nom du serveur échappés (aucune mention ni mise en forme injectable via
    un pseudo). Les seules mentions volontaires sont {mention} et {inviter},
    et l'envoi restreint de toute façon les notifications à ces deux
    membres (voir InviteListener._send_join_announce).
    """
    inviter_text = f"<@{inviter_id}>" if inviter_id is not None else FALLBACK_INVITER_TEXT
    safe_name = _safe(member.display_name)

    values = {
        "user": safe_name,
        "display_name": safe_name,
        "mention": member.mention,
        "id": str(member.id),
        "server": _safe(guild.name),
        "member_count": str(guild.member_count or 0),
        "inviter": inviter_text,
        "nombre_invite": str(inviter_total),
        # Ancienneté du compte : horodatage Discord relatif (« il y a 3 ans »,
        # dans la langue de chaque lecteur, toujours à jour).
        "account_age": f"<t:{int(member.created_at.timestamp())}:R>",
    }

    def _sub(match: re.Match) -> str:
        key = match.group(1)
        return values.get(key, match.group(0))

    return _VAR_RE.sub(_sub, template or "")
