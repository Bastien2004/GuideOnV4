"""
utils/giveaway_logic.py — Logique métier du système de giveaway.

Créé le 2026-12-01 (audit giveaway). Regroupe ce qui était dupliqué entre
la boucle de clôture (cogs/events/giveaway_listener.py), la vue de gestion
(views/giveaway/manage_view.py) et l'API, avec des comportements différents
selon le chemin (ex. "Terminer maintenant" n'annonçait rien). Toutes les
actions passent désormais par ces fonctions :

- check_eligibility() : blacklist + conditions (rôle requis/interdit,
  invitations, ancienneté serveur, âge du compte Discord) ;
- draw_winners() : tirage pondéré (participations bonus par rôle) avec
  REVÉRIFICATION de chaque candidat au moment du tirage (audit n°1) ;
- close_giveaway() : clôture unique et atomique (audit n°2), avec annonce
  publique et DM dans tous les cas (audit n°4), annulation propre si le
  serveur n'est plus accessible (audit n°10) ;
- reroll() : remplacement partiel des gagnants, anciens gagnants exclus,
  historique conservé (audit n°5) ;
- join_giveaway()/leave_giveaway() : participation via le bouton ;
- refresh_panel_now()/schedule_panel_refresh() : mise à jour du panneau,
  regroupée pour ne pas dépasser les limites Discord (audit n°3) ;
- adjust_end_time() : Prolonger / Réduire ;
- log_action() : journalisation dans les logs de modération (audit n°13).
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ui import Container, LayoutView, Separator, TextDisplay

from utils.db.models.giveaway import ENTRY_MODE_REACTION
from utils.managers.giveaway_manager import (
    add_participant,
    claim_end,
    count_participants,
    get_blacklisted_ids,
    get_giveaway,
    get_participants,
    is_blacklisted,
    is_participant,
    record_draw,
    remove_participant,
    set_participants,
    update_giveaway,
)

log = logging.getLogger(__name__)

GIVEAWAY_EMOJI = "🎉"

# Délai de regroupement des mises à jour du panneau public (secondes).
PANEL_REFRESH_DELAY = 10.0

# Bornes de Prolonger / Réduire.
MAX_TOTAL_DURATION = timedelta(days=365)   # fin au plus tard 1 an après la création
MIN_REMAINING = timedelta(seconds=10)      # Réduire ne peut pas descendre en dessous

# Tirage : générateur cryptographique (audit n°14).
_RNG = secrets.SystemRandom()

_pending_refresh: dict[str, asyncio.Task] = {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def safe_mentions(user_ids) -> discord.AllowedMentions:
    """Seuls les membres listés peuvent être notifiés. Jamais @everyone ni
    les rôles (avant : AllowedMentions(users=True) laissait everyone=True et
    roles=True par défaut — audit n°9)."""
    return discord.AllowedMentions(
        everyone=False, roles=False, replied_user=False,
        users=[discord.Object(id=u) for u in user_ids],
    )


# ======================================================
# ✅ Éligibilité
# ======================================================

async def check_eligibility(
    member: discord.Member, giveaway: dict, guild: discord.Guild,
    *, blacklisted_ids: Optional[set[int]] = None,
) -> Optional[str]:
    """None si le membre peut participer / gagner, sinon la raison du refus."""
    if blacklisted_ids is not None:
        if member.id in blacklisted_ids:
            return "Tu es **blacklist** du système de giveaway sur ce serveur."
    elif await is_blacklisted(guild.id, member.id):
        return "Tu es **blacklist** du système de giveaway sur ce serveur."

    req = giveaway.get("requirements") or {}

    role_id = req.get("role_id")
    if role_id:
        role = guild.get_role(role_id)
        if role is None:
            return f"Le rôle requis (`ID {role_id}`) est introuvable sur le serveur."
        if role not in member.roles:
            return f"Tu dois avoir le rôle {role.mention} pour participer."

    forbidden_id = req.get("forbidden_role_id")
    if forbidden_id:
        forbidden = guild.get_role(forbidden_id)
        if forbidden is not None and forbidden in member.roles:
            return f"Tu ne peux pas participer en ayant le rôle {forbidden.mention}."

    min_invites = req.get("min_invites")
    if min_invites:
        try:
            from utils.managers.invite_manager import get_user_stats
            total = (await get_user_stats(guild.id, member.id)).get("total", 0)
        except Exception:
            log.exception("[Giveaway] Lecture des invitations impossible (guild=%s)", guild.id)
            # Avant : total=0 et refus "tu en as 0", trompeur (audit n°8).
            return "Impossible de vérifier tes invitations pour le moment, réessaie dans quelques minutes."
        if total < min_invites:
            return (
                f"Il te faut au moins **{min_invites}** invitation(s) — "
                f"tu en as **{total}**."
            )

    min_age = req.get("min_server_age_days")
    if min_age:
        joined = _aware(member.joined_at)
        if joined is None:
            return "Impossible de vérifier ton ancienneté sur ce serveur."
        days = (_utcnow() - joined).days
        if days < min_age:
            return (
                f"Tu dois être sur ce serveur depuis au moins **{min_age}** jour(s) — "
                f"tu y es depuis **{days}**."
            )

    min_account = req.get("min_account_age_days")
    if min_account:
        created = _aware(member.created_at)
        days = (_utcnow() - created).days if created is not None else 0
        if days < min_account:
            return (
                f"Ton compte Discord doit avoir au moins **{min_account}** jour(s) — "
                f"il en a **{days}**."
            )

    return None


def entry_weight(member: discord.Member, giveaway: dict) -> int:
    """Nombre de chances au tirage : 1 + participations bonus des rôles du membre."""
    role_ids = {r.id for r in getattr(member, "roles", [])}
    extra = sum(int(b.get("extra", 0)) for b in giveaway.get("bonus_entries") or [] if b.get("role_id") in role_ids)
    return 1 + max(0, extra)


# ======================================================
# 🎲 Tirage
# ======================================================

async def draw_winners(
    guild: discord.Guild, giveaway: dict, pool: list[int], count: int,
    *, exclude: Optional[set[int]] = None,
) -> list[int]:
    """Tire `count` gagnants parmi `pool`.

    - Ordre aléatoire pondéré (chaque membre a `entry_weight()` chances ;
      méthode Efraimidis–Spirakis : clé = u^(1/poids), tri décroissant).
    - Chaque candidat est revérifié dans cet ordre (toujours sur le serveur,
      pas blacklisté, conditions toujours remplies) jusqu'à obtenir `count`
      gagnants : un membre parti ou blacklisté après avoir participé ne
      peut plus gagner (audit n°1).
    """
    if count <= 0:
        return []
    exclude = exclude or set()
    blacklisted = await get_blacklisted_ids(guild.id)

    keyed: list[tuple[float, discord.Member]] = []
    for uid in dict.fromkeys(pool):
        if uid in exclude:
            continue
        member = guild.get_member(uid)
        if member is None or member.bot:
            continue
        weight = entry_weight(member, giveaway)
        keyed.append((_RNG.random() ** (1.0 / weight), member))
    keyed.sort(key=lambda t: t[0], reverse=True)

    winners: list[int] = []
    for _, member in keyed:
        if len(winners) >= count:
            break
        if await check_eligibility(member, giveaway, guild, blacklisted_ids=blacklisted) is None:
            winners.append(member.id)
    return winners


# ======================================================
# 🖼️ Panneau public
# ======================================================

async def refresh_panel_now(guild: discord.Guild, giveaway_id: str) -> None:
    """Met à jour le panneau public immédiatement (sans re-télécharger le
    message : PartialMessage)."""
    from views.giveaway.panel_view import build_giveaway_panel

    data = await get_giveaway(giveaway_id)
    if data is None or data.get("message_id") is None:
        return
    channel = guild.get_channel(data["channel_id"])
    if channel is None or not hasattr(channel, "get_partial_message"):
        return
    data["participants_count"] = await count_participants(giveaway_id)
    try:
        await channel.get_partial_message(data["message_id"]).edit(view=build_giveaway_panel(data, guild))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        log.debug("[Giveaway] Panneau %s non modifiable", giveaway_id)


def schedule_panel_refresh(guild: discord.Guild, giveaway_id: str, delay: float = PANEL_REFRESH_DELAY) -> None:
    """Programme une mise à jour du panneau dans `delay` secondes. Les
    demandes suivantes pendant ce délai sont regroupées en une seule
    modification (avant : 1 GET + 1 PATCH à chaque clic — audit n°3)."""
    task = _pending_refresh.get(giveaway_id)
    if task is not None and not task.done():
        return

    async def _run() -> None:
        try:
            await asyncio.sleep(delay)
        finally:
            _pending_refresh.pop(giveaway_id, None)
        await refresh_panel_now(guild, giveaway_id)

    _pending_refresh[giveaway_id] = asyncio.create_task(_run())


# ======================================================
# 📣 Messages (annonces publiques et DM)
# ======================================================

def _mentions(ids: list[int]) -> str:
    return " ".join(f"<@{u}>" for u in ids)


def build_end_announcement(giveaway: dict, winners: list[int]) -> LayoutView:
    view = LayoutView(timeout=None)
    c = Container()
    if winners:
        c.add_item(TextDisplay("# 🎊 Giveaway terminé !"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"Félicitations à {_mentions(winners)} qui remporte(nt) :\n**{giveaway['prize']}**"
        ))
    else:
        c.add_item(TextDisplay("# 😔 Giveaway terminé"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"Aucun participant éligible — pas de gagnant pour **{giveaway['prize']}**."
        ))
    c.add_item(Separator())
    c.add_item(TextDisplay(f"-# ID `{giveaway['id']}` · GuideOn Studio"))
    view.add_item(c)
    return view


def build_reroll_announcement(giveaway: dict, new_winners: list[int]) -> LayoutView:
    view = LayoutView(timeout=None)
    c = Container()
    c.add_item(TextDisplay("# 🔄 Reroll — Nouveau(x) gagnant(s) !"))
    c.add_item(Separator())
    if new_winners:
        c.add_item(TextDisplay(f"Pour **{giveaway['prize']}** :\n{_mentions(new_winners)}"))
    else:
        c.add_item(TextDisplay(f"Aucun autre participant éligible pour **{giveaway['prize']}**."))
    c.add_item(Separator())
    c.add_item(TextDisplay(f"-# ID `{giveaway['id']}` · GuideOn Studio"))
    view.add_item(c)
    return view


def build_winner_dm(guild: discord.Guild, giveaway: dict) -> LayoutView:
    view = LayoutView(timeout=None)
    c = Container()
    c.add_item(TextDisplay("# 🏆 Tu as gagné !"))
    c.add_item(Separator())
    c.add_item(TextDisplay(f"Félicitations ! Tu as remporté :\n**{giveaway['prize']}**"))
    c.add_item(Separator())
    c.add_item(TextDisplay(
        f"-# 🏠 Serveur : {guild.name}\n"
        f"-# 🆔 ID : `{giveaway['id']}`\n"
        f"-# 🎤 Organisateur : <@{giveaway['host_id']}>"
    ))
    c.add_item(Separator())
    c.add_item(TextDisplay("-# Contacte l'organisateur pour récupérer ton lot."))
    view.add_item(c)
    return view


async def _announce(guild: discord.Guild, giveaway: dict, view: LayoutView, notify: list[int]) -> None:
    channel = guild.get_channel(giveaway["channel_id"])
    if channel is None:
        return
    try:
        await channel.send(view=view, allowed_mentions=safe_mentions(notify))
    except (discord.Forbidden, discord.HTTPException):
        log.warning("[Giveaway] Annonce publique impossible %s (guild=%s)", giveaway["id"], guild.id)


async def _dm_winners(guild: discord.Guild, giveaway: dict, winners: list[int]) -> None:
    """DM aux gagnants — indépendant de l'existence du salon (audit n°10)."""
    for uid in winners:
        member = guild.get_member(uid)
        if member is None or member.bot:
            continue
        try:
            await member.send(view=build_winner_dm(guild, giveaway))
        except (discord.Forbidden, discord.HTTPException):
            pass


# ======================================================
# 🧾 Journalisation
# ======================================================

async def log_action(guild_id: int, actor_id: int, action: str, giveaway: dict, detail: Optional[str] = None) -> None:
    """Journalise une action de gestion dans le salon de logs de modération."""
    try:
        from utils.managers.mod_log_manager import send_log
        fields = [
            ("Modérateur", f"<@{actor_id}>", True),
            ("Action", action, True),
            ("Giveaway", f"`{giveaway['id']}` · {str(giveaway.get('prize', ''))[:200]}", False),
        ]
        if detail:
            fields.append(("Détail", detail[:1000], False))
        await send_log(guild_id, "mod_action", fields)
    except Exception:
        log.exception("[Giveaway] Journalisation impossible (guild=%s)", guild_id)


# ======================================================
# 🏁 Clôture
# ======================================================

async def _reconcile_reactions(guild: discord.Guild, giveaway: dict, pool: list[int]) -> list[int]:
    """Anciens giveaways à réaction : la liste réelle des participants est
    celle des membres qui ont la réaction 🎉 au moment du tirage (couvre les
    réactions faites ou retirées pendant une coupure du bot — audit n°6)."""
    channel = guild.get_channel(giveaway["channel_id"])
    if channel is None or giveaway.get("message_id") is None:
        return pool
    try:
        msg = await channel.fetch_message(giveaway["message_id"])
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return pool
    reaction = next((r for r in msg.reactions if str(r.emoji) == GIVEAWAY_EMOJI), None)
    if reaction is None:
        return pool
    reactors: set[int] = set()
    try:
        async for user in reaction.users(limit=None):
            if not user.bot:
                reactors.add(user.id)
    except (discord.Forbidden, discord.HTTPException):
        return pool
    added, removed = await set_participants(giveaway["id"], reactors)
    if added or removed:
        log.info(
            "[Giveaway] Réconciliation des réactions %s : +%d / -%d participant(s)",
            giveaway["id"], added, removed,
        )
    return list(reactors)


async def close_giveaway(bot: discord.Client, giveaway_id: str, *, actor_id: Optional[int] = None) -> Optional[list[int]]:
    """Clôture un giveaway : tirage, panneau, annonce publique, DM.

    Renvoie la liste des gagnants, ou None si le giveaway était introuvable,
    déjà terminé, ou en cours de clôture ailleurs (claim_end atomique).
    """
    giveaway = await get_giveaway(giveaway_id)
    if giveaway is None or giveaway["ended"]:
        return None

    guild = bot.get_guild(giveaway["guild_id"])
    if guild is None:
        # Le bot n'est plus sur le serveur : on annule UNE fois au lieu de
        # retenter (et de logguer) toutes les 30 s indéfiniment (audit n°10).
        if await claim_end(giveaway_id):
            await record_draw(giveaway_id, [], {"type": "cancelled", "reason": "guild_unavailable"})
            log.info(
                "[Giveaway] %s annulé : serveur %s inaccessible (bot retiré ?)",
                giveaway_id, giveaway["guild_id"],
            )
            return []
        return None

    if not await claim_end(giveaway_id):
        return None

    pool = await get_participants(giveaway_id)
    if giveaway.get("entry_mode") == ENTRY_MODE_REACTION:
        pool = await _reconcile_reactions(guild, giveaway, pool)

    winners = await draw_winners(guild, giveaway, pool, giveaway["winners_count"])
    final = await record_draw(giveaway_id, winners, {
        "type": "draw", "winners": winners, "by": actor_id, "participants": len(pool),
    }) or giveaway
    log.info(
        "[Giveaway] Clôture %s (guild=%s) : %d participant(s) → %d gagnant(s)%s",
        giveaway_id, guild.id, len(pool), len(winners),
        f" (manuelle par {actor_id})" if actor_id else "",
    )

    await refresh_panel_now(guild, giveaway_id)
    await _announce(guild, final, build_end_announcement(final, winners), winners)
    await _dm_winners(guild, final, winners)
    if actor_id is not None:
        await log_action(
            guild.id, actor_id, "Giveaway terminé manuellement", final,
            f"Gagnant(s) : {_mentions(winners) or 'aucun'}",
        )
    return winners


# ======================================================
# 🔄 Reroll partiel
# ======================================================

def _past_winners(giveaway: dict) -> set[int]:
    """Tous les gagnants actuels et passés (tirage initial + rerolls)."""
    past: set[int] = set(giveaway.get("winners") or [])
    for entry in giveaway.get("winners_history") or []:
        past.update(entry.get("winners") or [])
        past.update(entry.get("new") or [])
    return past


async def count_eligible_replacements(guild: discord.Guild, giveaway: dict, *, limit: int) -> int:
    """Nombre de participants pouvant encore être tirés lors d'un reroll
    (éligibles et jamais gagnants), plafonné à `limit` pour s'arrêter dès
    qu'on en a trouvé assez. Sert à désactiver le bouton de reroll quand
    personne ne peut remplacer les gagnants (Paul, 2026-12-01)."""
    if limit <= 0:
        return 0
    pool = await get_participants(giveaway["id"])
    return len(await draw_winners(guild, giveaway, pool, limit, exclude=_past_winners(giveaway)))

async def reroll(
    bot: discord.Client, giveaway_id: str, *, replace: Optional[list[int]], actor_id: int,
) -> tuple[list[int], list[int]] | str:
    """Remplace tout ou partie des gagnants.

    `replace` : gagnants à remplacer (None = tous). Les gagnants conservés
    restent ; les nouveaux sont tirés parmi les participants éligibles, en
    excluant TOUS les gagnants passés (historique). Renvoie
    (nouveaux, remplacés) ou un message d'erreur.
    """
    giveaway = await get_giveaway(giveaway_id)
    if giveaway is None:
        return "Giveaway introuvable."
    if not giveaway["ended"]:
        return "Le giveaway n'est pas encore terminé."
    guild = bot.get_guild(giveaway["guild_id"])
    if guild is None:
        return "Serveur introuvable."

    current = list(giveaway.get("winners") or [])
    if current:
        replaced = current if replace is None else [w for w in current if w in set(replace)]
        if not replaced:
            return "Sélectionne au moins un gagnant à remplacer."
        to_draw = len(replaced)
    else:
        replaced = []
        to_draw = giveaway["winners_count"]
    kept = [w for w in current if w not in set(replaced)]

    pool = await get_participants(giveaway_id)
    new = await draw_winners(guild, giveaway, pool, to_draw, exclude=_past_winners(giveaway))
    # Jamais de gagnant retiré sans remplaçant : si on ne trouve pas assez
    # de participants éligibles, rien n'est modifié (avant, le gagnant
    # remplacé disparaissait et ne pouvait plus être remis — audit final).
    if not new:
        return "Aucun participant éligible pour un reroll : rien n'a été modifié."
    if current and len(new) < len(replaced):
        return (
            f"Seulement **{len(new)}** remplaçant(s) éligible(s) pour **{len(replaced)}** gagnant(s) "
            f"sélectionné(s) : rien n'a été modifié. Sélectionne au plus **{len(new)}** gagnant(s)."
        )
    final = await record_draw(giveaway_id, kept + new, {
        "type": "reroll", "replaced": replaced, "new": new, "by": actor_id,
    }) or giveaway

    await refresh_panel_now(guild, giveaway_id)
    await _announce(guild, final, build_reroll_announcement(final, new), new)
    await _dm_winners(guild, final, new)
    await log_action(
        guild.id, actor_id, "Reroll de giveaway", final,
        f"Remplacé(s) : {_mentions(replaced) or 'aucun'}\nNouveau(x) : {_mentions(new) or 'aucun'}",
    )
    return new, replaced


# ======================================================
# 🙋 Participation (bouton)
# ======================================================

JOIN_OK, JOIN_ALREADY, JOIN_REFUSED, JOIN_CLOSED, JOIN_MISSING = (
    "joined", "already", "refused", "closed", "missing",
)


async def join_giveaway(member: discord.Member, giveaway_id: str) -> tuple[str, str, Optional[dict]]:
    """Inscrit un membre. Renvoie (statut, message, giveaway)."""
    giveaway = await get_giveaway(giveaway_id)
    if giveaway is None or giveaway["guild_id"] != member.guild.id:
        return JOIN_MISSING, "Ce giveaway n'existe plus.", None
    if giveaway["ended"] or _utcnow() >= _aware(giveaway["end_time"]):
        return JOIN_CLOSED, "Ce giveaway est **terminé**, les participations sont closes.", giveaway
    if await is_participant(giveaway_id, member.id):
        return JOIN_ALREADY, f"Tu participes **déjà** au giveaway **{giveaway['prize']}**.", giveaway
    reason = await check_eligibility(member, giveaway, member.guild)
    if reason is not None:
        return JOIN_REFUSED, f"Tu **ne peux pas** participer à **{giveaway['prize']}** :\n-# {reason}", giveaway
    if not await add_participant(giveaway_id, member.id):
        return JOIN_ALREADY, f"Tu participes **déjà** au giveaway **{giveaway['prize']}**.", giveaway
    schedule_panel_refresh(member.guild, giveaway_id)
    weight = entry_weight(member, giveaway)
    bonus = f"\n-# 🍀 Grâce à tes rôles, tu as **{weight}** chances au tirage." if weight > 1 else ""
    end_ts = int(_aware(giveaway["end_time"]).timestamp())
    return JOIN_OK, (
        f"Participation **confirmée** pour **{giveaway['prize']}** ! "
        f"Tirage <t:{end_ts}:R>.{bonus}"
    ), giveaway


async def leave_giveaway(member: discord.Member, giveaway_id: str) -> tuple[bool, str]:
    giveaway = await get_giveaway(giveaway_id)
    if giveaway is None:
        return False, "Ce giveaway n'existe plus."
    if giveaway["ended"]:
        return False, "Ce giveaway est déjà **terminé**."
    removed = await remove_participant(giveaway_id, member.id)
    if removed:
        schedule_panel_refresh(member.guild, giveaway_id)
        return True, f"Tu ne participes plus à **{giveaway['prize']}**."
    return False, "Tu ne participais pas à ce giveaway."


# ======================================================
# ⏱️ Prolonger / Réduire
# ======================================================

async def adjust_end_time(giveaway_id: str, delta_seconds: int) -> tuple[Optional[dict], Optional[str]]:
    """Décale la fin d'un giveaway en cours de `delta_seconds` (positif :
    prolonger, négatif : réduire). Renvoie (giveaway mis à jour, erreur)."""
    giveaway = await get_giveaway(giveaway_id)
    if giveaway is None or giveaway["ended"]:
        return None, "Giveaway introuvable ou déjà terminé."
    now = _utcnow()
    current_end = _aware(giveaway["end_time"])
    new_end = current_end + timedelta(seconds=delta_seconds)

    if delta_seconds < 0:
        if new_end < now + MIN_REMAINING:
            remaining = max(0, int((current_end - now).total_seconds()))
            return None, (
                f"Impossible de réduire autant : il ne reste que **{remaining} s**. "
                f"Utilise **Terminer** pour clôturer maintenant."
            )
    else:
        created = _aware(giveaway.get("created_at")) or now
        limit = created + MAX_TOTAL_DURATION
        if new_end > limit:
            return None, f"La fin ne peut pas dépasser <t:{int(limit.timestamp())}:f> (1 an après la création)."

    updated = await update_giveaway(giveaway_id, end_time=new_end)
    return updated, None
