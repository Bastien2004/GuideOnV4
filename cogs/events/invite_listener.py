"""
cogs/events/invite_listener.py — Tracking des invitations Discord.

commands.Cog avec setup() → chargé automatiquement par _load_cogs_from_directory
(rglob récursif sur cogs/). Maintient un cache des invites par serveur et
détecte, à chaque on_member_join, l'invite utilisée pour attribuer l'arrivée
au bon inviteur.

Logique métier (V4) :

- on_ready : peuple le cache pour chaque guild où le système est activé.
- on_invite_create / on_invite_delete : maintiennent le cache à jour, mais
  UNIQUEMENT pour les guildes dont le cache a été entièrement initialisé
  (sinon un cache partiel faisait attribuer une arrivée vanity au créateur
  d'un vieux lien — audit 2026-12-01, n°5). Le cache est (re)construit à
  l'activation du système depuis /invite config (refresh_guild) et libéré à
  la désactivation ou au départ du bot (drop_guild).
- on_member_join :
    1. ignore les bots
    2. si système désactivé pour la guild → skip
    3. compare invites actuelles vs cache → identifie le code utilisé
    4. détermine "fake" si compte < 7 jours (règle V3) — informatif seulement
    5. record_join() : crée le lien membre→inviteur ; crédite +1 SEULEMENT si
       le membre n'a pas déjà un crédit en vigueur (un membre ne rapporte
       qu'un point à la fois, même s'il part et revient) et s'il est encore
       sur le serveur (sinon il est reparti pendant le traitement)
    6. met à jour le cache
    7. aligne le rôle-récompense de l'inviteur sur son nouveau total
    8. si announce_active et announce_channel_id configurés → poste le message
       permanent "qui a invité qui" dans le salon configuré (Paul, 2026-09-28 :
       indépendant du rôle-récompense, posté même si inviter_id est None)
- on_member_remove :
    1. ignore les bots / si système désactivé
    2. prend le MÊME verrou de guilde que on_member_join (sans ça, un départ
       traité pendant que l'arrivée attendait encore Discord était ignoré et
       l'inviteur gardait +1 à vie — audit 2026-12-01, n°2)
    3. mark_left() : pénalité "left" pour l'inviteur qui détient le crédit
       du membre, uniquement si départ < 24h après ce crédit (règle V3)
    4. aligne le rôle-récompense de l'inviteur pénalisé

⚠️ Détection : deux mécanismes complémentaires.

1. Invite à usages multiples (illimité ou non) : toujours présente dans
   `guild.invites()` après le join, avec `uses` incrémenté → détectée par
   diff de compteur (mécanisme historique, inchangé).

2. Invite à usage UNIQUE (max_uses=1) ou qui vient d'atteindre son max_uses :
   Discord la SUPPRIME dès qu'elle est consommée. Elle est donc absente de
   `guild.invites()` au moment où on_member_join s'exécute — un simple diff
   de compteur ne peut jamais la voir puisqu'elle a disparu de la liste
   observée. C'était un bug réel : toute arrivée via un lien à usage unique
   n'était jamais attribuée (inviter_id restait toujours None). Corrigé en
   gardant, pour chaque code, un instantané (uses/max_uses/inviter) — à la
   fois dans le cache courant et dans un tampon `_recent_deletes` alimenté
   par on_invite_delete — et en traitant comme candidate toute invite connue
   qui a disparu alors qu'elle était sur le point d'atteindre son max_uses.

Cas non détectables (limite inhérente à une détection par diff, non
spécifique à cette correction) : arrivée via vanity URL, lien externe,
race condition (deux arrivées quasi simultanées sur deux invites différentes
avant rafraîchissement du cache). Dans ces cas, le lien est enregistré avec
inviter_id=None (pas de pénalité au départ, pas d'incrémentation regular/fake).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands

from utils.db.models.invite import DEFAULT_ANNOUNCE_MESSAGE
from utils.invite_render import render_announce_template
from utils.invite_rewards import sync_reward_role
from utils.managers.invite_manager import (
    forget_guild,
    load_invite_config,
    mark_left,
    record_join,
)

log = logging.getLogger(__name__)

# Règles métier (fidèles V3, non configurables).
FAKE_ACCOUNT_AGE = timedelta(days=7)
LEFT_PENALTY_WINDOW = timedelta(days=1)

# Durée pendant laquelle une invite tout juste supprimée reste consultable
# pour l'attribution d'un join (voir _recent_deletes ci-dessous).
RECENT_DELETE_TTL_SECONDS = 15.0

# 2026-10-01 (Paul) : pause entre deux guildes lors du peuplement du cache
# au on_ready. Sans ça, un bot présent sur beaucoup de serveurs envoie une
# rafale de GET /guilds/{id}/invites quasi simultanée à chaque (re)connexion
# (reconnexion = resume/reconnect Discord, pas juste un démarrage à froid),
# ce qui déclenche du 429 en cascade sur cet endpoint. Valeur volontairement
# modeste : juste assez pour étaler la rafale, pas pour ralentir le démarrage
# de façon perceptible.
READY_REFRESH_DELAY_SECONDS = 0.5

# 2026-10-04 (Paul) : une tentative de ré-essai sur guild.invites() dans le
# join (voie chaude). Sans ça, un simple échec HTTP transitoire (ex: 429 —
# "encore beaucoup de rate limite" côté Paul ; discord.py abandonne parfois
# ses propres ré-essais internes sous forte pression plutôt que d'attendre
# un délai jugé trop long, cf. discord/http.py) rendait l'attribution
# totalement impossible pour CE join — y compris pour un lien d'invitation
# parfaitement normal, pas seulement les cas vanity/externe — et retombait
# sur le même texte de repli que ces derniers.
INVITES_FETCH_RETRY_DELAY_SECONDS = 1.5

InviteSnapshot = dict  # {"uses": int, "max_uses": int, "inviter_id": int | None, "inviter_is_bot": bool}


class InviteListener(commands.Cog):
    """Cog de tracking des invitations."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # {guild_id: {code: InviteSnapshot}} — instantané complet (pas
        # seulement le compteur "uses") afin de pouvoir attribuer un join même
        # quand l'invite a disparu (usage unique consommé).
        self._invite_cache: dict[int, dict[str, InviteSnapshot]] = {}
        # {guild_id: {code: {**InviteSnapshot, "deleted_at": float}}} — tampon
        # des invites tout juste supprimées, pour couvrir le cas où
        # on_invite_delete traite la suppression AVANT que on_member_join
        # n'ait eu la main sur le lock (l'ordre relatif des deux events n'est
        # pas garanti par la gateway).
        self._recent_deletes: dict[int, dict[str, InviteSnapshot]] = {}
        # Lock par guild pour sérialiser cache_invites ↔ on_member_join ↔ on_invite_delete.
        self._guild_locks: dict[int, asyncio.Lock] = {}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _lock_for(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[guild_id] = lock
        return lock

    @staticmethod
    def _snapshot_invite(invite: discord.Invite) -> InviteSnapshot:
        inviter = invite.inviter
        return {
            "uses": invite.uses or 0,
            "max_uses": getattr(invite, "max_uses", 0) or 0,
            "inviter_id": inviter.id if inviter is not None else None,
            "inviter_is_bot": bool(inviter is not None and inviter.bot),
        }

    def _prune_recent_deletes(self, guild_id: int) -> None:
        recent = self._recent_deletes.get(guild_id)
        if not recent:
            return
        now = time.monotonic()
        expired = [
            code for code, snap in recent.items()
            if now - snap.get("deleted_at", 0.0) > RECENT_DELETE_TTL_SECONDS
        ]
        for code in expired:
            recent.pop(code, None)

    @staticmethod
    async def _fetch_invites_with_retry(guild: discord.Guild) -> list[discord.Invite]:
        """guild.invites() avec UNE tentative de ré-essai en cas d'échec HTTP
        transitoire (voir INVITES_FETCH_RETRY_DELAY_SECONDS ci-dessus). Lève
        discord.Forbidden tel quel (permanent, inutile de ré-essayer) ;
        discord.HTTPException n'est levée qu'après le ré-essai."""
        try:
            return await guild.invites()
        except discord.Forbidden:
            # Permanent (permission manquante) : aucune raison de ré-essayer.
            raise
        except discord.HTTPException:
            log.warning(
                "[Invite] Échec récupération invites guild=%s, nouvelle tentative dans %.1fs",
                guild.id, INVITES_FETCH_RETRY_DELAY_SECONDS,
            )
            await asyncio.sleep(INVITES_FETCH_RETRY_DELAY_SECONDS)
            return await guild.invites()

    async def _refresh_cache(self, guild: discord.Guild) -> dict[str, InviteSnapshot] | None:
        """
        Récupère les invites Discord et écrit le cache de la guild. Renvoie le
        nouveau cache, ou None si on n'a pas la permission de lire les invites.
        """
        try:
            invites = await self._fetch_invites_with_retry(guild)
        except discord.Forbidden:
            log.warning(
                "[Invite] Permission 'Gérer le serveur' manquante → cache impossible "
                "pour la guild %s (%s)",
                guild.name, guild.id,
            )
            return None
        except discord.HTTPException:
            log.exception("[Invite] Échec récupération invites guild %s (après ré-essai)", guild.id)
            return None

        cache = {invite.code: self._snapshot_invite(invite) for invite in invites}
        self._invite_cache[guild.id] = cache
        return cache

    async def refresh_guild(self, guild: discord.Guild) -> bool:
        """(Re)construit entièrement le cache d'une guilde. À appeler quand
        le système vient d'être activé. Renvoie True si le cache est prêt."""
        async with self._lock_for(guild.id):
            self._recent_deletes.pop(guild.id, None)
            return (await self._refresh_cache(guild)) is not None

    def drop_guild(self, guild_id: int) -> None:
        """Libère les caches d'une guilde (système désactivé, bot retiré)."""
        self._invite_cache.pop(guild_id, None)
        self._recent_deletes.pop(guild_id, None)
        lock = self._guild_locks.get(guild_id)
        if lock is not None and not lock.locked():
            self._guild_locks.pop(guild_id, None)

    @staticmethod
    def _resolve_inviter(
        inviter_id: Optional[int], inviter_is_bot: bool, joining_member_id: int
    ) -> Optional[int]:
        """Filtre les inviteurs invalides (bot, ou membre s'auto-invitant)."""
        if inviter_id is None or inviter_is_bot or inviter_id == joining_member_id:
            return None
        return inviter_id

    @classmethod
    def _detect_used_code(
        cls,
        before: dict[str, InviteSnapshot],
        recent_deleted: dict[str, InviteSnapshot],
        current: dict[str, "discord.Invite"],
        joining_member_id: int,
    ) -> Optional[tuple[str, Optional[int]]]:
        """
        Détermine l'invite utilisée pour ce join. Renvoie (code, inviter_id)
        ou None si ambigu/indétectable. `inviter_id` est déjà filtré (bot /
        auto-invitation exclus).

        Deux sources de candidats, PAS équivalentes en fiabilité :

        1. Invite toujours présente dans `current`, avec uses incrémenté par
           rapport à `before` (invite à usages multiples, y compris illimitée).
           Signal direct : ce compteur ne peut avoir bougé QUE via un join sur
           CE code, pendant la fenêtre avant/après lue par CET appel.

        2. Invite connue (dans `before` OU `recent_deleted`) mais absente de
           `current`, qui était sur le point d'atteindre son max_uses — c'est
           la signature d'une invite à usage unique (ou dernier usage
           disponible) qui vient d'être consommée puis supprimée par Discord.
           Signal indirect/heuristique : `recent_deleted` couvre une fenêtre de
           RECENT_DELETE_TTL_SECONDS (15s) qui peut très bien contenir la
           suppression d'une invite SANS AUCUN RAPPORT avec ce join précis —
           une révocation manuelle par un admin (y compris d'un lien jamais
           utilisé : uses=0, max_uses=1 déclenche trivialement `uses+1 >=
           max_uses`), ou la consommation d'un lien à usage unique par un
           AUTRE membre quelques secondes plus tôt. Fusionner aveuglément ces
           candidats avec ceux du mécanisme 1 créait une fausse ambiguïté :
           un join par ailleurs parfaitement identifiable (mécanisme 1, un
           seul candidat) perdait toute attribution dès qu'une invite à usage
           limité disparaissait pour une raison totalement indépendante dans
           les 15 secondes précédentes. Bug confirmé par
           test_detect_used_code.py (cas 3 et 4, 2026-10-14).

        Pour corriger ça sans réintroduire de mauvaise attribution dans le cas
        inverse (deux joins réellement simultanés sur deux codes différents,
        where mécanisme 1 trouve déjà 2 candidats et reste ambigu comme
        avant) : si le mécanisme 1 (direct) trouve EXACTEMENT un candidat, on
        le retourne immédiatement, sans même consulter le mécanisme 2
        (heuristique). Le mécanisme 2 n'est consulté que si le mécanisme 1 n'a
        rien trouvé — c'est exactement le cas qu'il a été conçu pour couvrir
        (lien à usage unique disparu AVANT que `current` ne soit lu, donc
        aucun candidat possible côté mécanisme 1).
        """
        primary_candidates: list[tuple[str, Optional[int]]] = []

        # 1) Compteur incrémenté sur une invite toujours en vie — signal direct.
        for code, invite in current.items():
            old = before.get(code)
            new_uses = invite.uses or 0
            inviter = invite.inviter
            inviter_id = inviter.id if inviter is not None else None
            inviter_is_bot = bool(inviter is not None and inviter.bot)

            if old is None:
                # Invite apparue entre deux events (race) : si uses >= 1 et le
                # cache ne la connaissait pas encore, on la considère candidate.
                if new_uses >= 1:
                    primary_candidates.append((code, cls._resolve_inviter(inviter_id, inviter_is_bot, joining_member_id)))
            elif new_uses > old.get("uses", 0):
                primary_candidates.append((code, cls._resolve_inviter(inviter_id, inviter_is_bot, joining_member_id)))

        if len(primary_candidates) == 1:
            # Signal direct et non-ambigu pour CE join : on fait confiance au
            # mécanisme 1 sans laisser une suppression indépendante (mécanisme
            # 2, voir ci-dessus) venir créer une fausse ambiguïté.
            return primary_candidates[0]
        if len(primary_candidates) > 1:
            # Déjà ambigu entre plusieurs candidats directs (vraie race sur
            # deux codes différents) : le mécanisme 2 ne peut rien désambiguïser
            # ici, inutile de l'interroger.
            return None

        # Mécanisme 1 muet (aucune invite encore en vie n'a vu son compteur
        # bouger) : on retombe sur le mécanisme 2, heuristique, qui couvre le
        # cas "lien à usage unique déjà disparu de `current`".
        fallback_candidates: list[tuple[str, Optional[int]]] = []
        known_gone_sources: dict[str, InviteSnapshot] = {**before, **recent_deleted}
        for code, snap in known_gone_sources.items():
            if code in current:
                continue
            max_uses = snap.get("max_uses", 0)
            uses = snap.get("uses", 0)
            # max_uses=0 signifie illimité chez Discord : une invite illimitée
            # ne disparaît jamais "d'usure", donc on ne considère ce cas que
            # pour une invite à usages limités sur le point d'être épuisée.
            if max_uses and uses + 1 >= max_uses:
                fallback_candidates.append((
                    code,
                    cls._resolve_inviter(
                        snap.get("inviter_id"), snap.get("inviter_is_bot", False), joining_member_id,
                    ),
                ))

        if len(fallback_candidates) == 1:
            return fallback_candidates[0]
        return None  # ambigu ou aucun

    # ------------------------------------------------------------------
    # 📨 Annonce "qui a invité qui" (Paul, 2026-09-28 ; message brut depuis
    # le 2026-10-04 — voir utils/invite_render.py)
    # ------------------------------------------------------------------

    async def _send_join_announce(
        self, guild: discord.Guild, member: discord.Member, inviter_id: Optional[int], cfg: dict,
        inviter_total: int = 0,
    ) -> None:
        """Poste le message permanent "qui a invité qui" dans le salon
        configuré, si l'annonce est activée. `inviter_id` est celui déjà
        résolu par on_member_join (aucun nouvel appel guild.invites() ici :
        on ne veut surtout pas ajouter de requête Discord supplémentaire
        sur cette voie chaude, cf. docstring du module sur le risque de
        rate-limit en cas d'arrivées massives). Message brut (texte simple,
        pas de Container/LayoutView Components V2) : plus besoin de
        ré-édition de réparation de mention, une mention dans `content` est
        toujours résolue dès le premier envoi. `inviter_total` (variable
        {nombre_invite}) est le total déjà calculé par record_join() — pas
        de requête supplémentaire non plus."""
        if not cfg.get("announce_active"):
            return
        channel_id = cfg.get("announce_channel_id")
        if not channel_id:
            return

        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None

        if not isinstance(channel, discord.TextChannel):
            log.warning(
                "[Invite] Salon d'annonce %s introuvable/invalide (guild=%s)",
                channel_id, guild.id,
            )
            return

        me = guild.me
        if me is not None:
            perms = channel.permissions_for(me)
            if not (perms.send_messages and perms.view_channel):
                log.warning(
                    "[Invite] Permissions insuffisantes dans #%s pour l'annonce d'invitation (guild=%s)",
                    channel.name, guild.id,
                )
                return

        template = cfg.get("announce_message") or DEFAULT_ANNOUNCE_MESSAGE
        rendered = render_announce_template(
            template, member=member, inviter_id=inviter_id, guild=guild, inviter_total=inviter_total,
        )

        # Seuls le nouveau membre et son inviteur peuvent être notifiés
        # (avant : users=True laissait passer n'importe quelle mention
        # d'utilisateur présente dans le texte — audit 2026-12-01, n°7).
        notify: list[discord.abc.Snowflake] = [member]
        if inviter_id is not None:
            notify.append(discord.Object(id=inviter_id))
        try:
            await channel.send(
                content=rendered,
                allowed_mentions=discord.AllowedMentions(users=notify, roles=False, everyone=False),
            )
        except discord.Forbidden:
            log.warning(
                "[Invite] Forbidden en envoyant l'annonce d'invitation dans #%s (guild=%s)",
                channel.name, guild.id,
            )
            return
        except discord.HTTPException:
            log.exception("[Invite] Erreur HTTP en envoyant l'annonce d'invitation (guild=%s)", guild.id)
            return

    # ------------------------------------------------------------------
    # Listeners
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Peuple le cache des invites pour chaque guild au démarrage.

        Ne rafraîchit QUE les guildes où le système d'invitations est activé
        (`cfg["enabled"]`) : avant ce correctif, on appelait guild.invites()
        pour TOUTES les guildes du bot à chaque on_ready, y compris celles
        qui n'utilisent pas la fonctionnalité — le gros des 429 observés sur
        GET /guilds/{id}/invites venait de là (voir aussi les warnings
        "Permission 'Gérer le serveur' manquante" juste avant/après : même
        signe, on interrogeait des guildes qui n'ont même pas activé/donné
        la permission pour ce système). On étale aussi les appels restants
        (READY_REFRESH_DELAY_SECONDS) pour éviter une rafale simultanée sur
        un bot présent sur beaucoup de serveurs actifs.
        """
        refreshed = 0
        for guild in self.bot.guilds:
            cfg = await load_invite_config(guild.id)
            if not cfg.get("enabled"):
                continue
            await self._refresh_cache(guild)
            refreshed += 1
            await asyncio.sleep(READY_REFRESH_DELAY_SECONDS)
        log.info(
            "[Invite] Cache initialisé pour %d guild(s) (système activé) sur %d guild(s) au total",
            refreshed, len(self.bot.guilds),
        )

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        guild = invite.guild
        if not isinstance(guild, discord.Guild):
            return
        async with self._lock_for(guild.id):
            cache = self._invite_cache.get(guild.id)
            if cache is None:
                # Cache jamais initialisé (système désactivé, ou pas encore
                # rafraîchi) : surtout ne pas créer un cache PARTIEL, qui
                # ferait passer tous les anciens liens pour des candidats au
                # premier join (audit 2026-12-01, n°5).
                return
            cache[invite.code] = self._snapshot_invite(invite)
            self._prune_recent_deletes(guild.id)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        guild = invite.guild
        if not isinstance(guild, discord.Guild):
            return
        async with self._lock_for(guild.id):
            cache = self._invite_cache.get(guild.id)
            if cache is None:
                # Même raison que on_invite_create : rien à suivre tant que
                # le cache de la guilde n'est pas initialisé.
                return
            entry = cache.pop(invite.code, None)
            if entry is None:
                # Invite jamais vue dans notre cache (bot lancé après sa
                # création, par ex.) : on reconstruit un instantané minimal
                # depuis l'objet fourni par l'event.
                entry = self._snapshot_invite(invite)

            recent = self._recent_deletes.setdefault(guild.id, {})
            recent[invite.code] = {**entry, "deleted_at": time.monotonic()}
            self._prune_recent_deletes(guild.id)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return

        guild = member.guild
        cfg = await load_invite_config(guild.id)
        if not cfg.get("enabled"):
            return

        async with self._lock_for(guild.id):
            # Récupération des invites actuelles (avec ré-essai sur échec
            # HTTP transitoire, cf. INVITES_FETCH_RETRY_DELAY_SECONDS plus
            # haut : sans ça, un join via un lien parfaitement normal retombe
            # sur le même texte de repli "vanity/externe" dès que cet appel
            # échoue une seule fois).
            try:
                current_list = await self._fetch_invites_with_retry(guild)
            except discord.Forbidden:
                log.warning(
                    "[Invite] Pas de permission pour lire les invites (guild=%s) "
                    "— arrivée de %s non attribuée",
                    guild.id, member.id,
                )
                current_list = []
            except discord.HTTPException:
                log.exception("[Invite] Erreur récup invites (guild=%s, après ré-essai)", guild.id)
                current_list = []

            current_by_code = {inv.code: inv for inv in current_list}

            # Cache pas encore initialisé : on initialise et on enregistre le
            # lien sans inviteur (membre arrivé avant le 1er load).
            if guild.id not in self._invite_cache:
                self._invite_cache[guild.id] = {
                    code: self._snapshot_invite(inv) for code, inv in current_by_code.items()
                }
                used = None
            else:
                before = self._invite_cache[guild.id]
                recent_deleted = self._recent_deletes.get(guild.id, {})
                self._prune_recent_deletes(guild.id)

                used = self._detect_used_code(before, recent_deleted, current_by_code, member.id)

                # MAJ du cache (instantané complet)
                self._invite_cache[guild.id] = {
                    code: self._snapshot_invite(inv) for code, inv in current_by_code.items()
                }
                # Le code identifié comme consommé ne doit plus servir à
                # attribuer un futur join (évite une double-attribution si un
                # 2e join arrivait après coup sur le même code déjà disparu).
                if used is not None:
                    recent_deleted.pop(used[0], None)

            # Détermination inviter + fake
            inviter_id = None
            invite_code = None
            if used is not None:
                invite_code, inviter_id = used

            is_fake = self._is_fake_account(member) if inviter_id is not None else False

            # Le membre est-il toujours là ? Le cache membres de discord.py
            # est mis à jour AVANT la diffusion de on_member_remove : s'il
            # est reparti pendant qu'on interrogeait Discord, on enregistre
            # le lien mais sans créditer personne (audit 2026-12-01, n°2 —
            # arrivée suivie d'un départ immédiat, typique des bots de raid).
            still_here = guild.get_member(member.id) is not None

            # Enregistrement (lien + crédit éventuel), SOUS le verrou de la
            # guilde : on_member_remove prend le même verrou, donc un départ
            # est toujours traité après l'écriture du lien.
            try:
                join_result = await record_join(
                    guild.id, member.id, inviter_id, invite_code, is_fake,
                    allow_credit=still_here,
                )
            except Exception:
                log.exception(
                    "[Invite] record_join échoué (guild=%s, member=%s)", guild.id, member.id
                )
                return

        inviter_stats = join_result["stats"]
        log.info(
            "[Invite] Join %s (guild=%s) inviter=%s code=%s fake=%s crédité=%s%s total_inviter=%d",
            member.id, guild.id, inviter_id, invite_code, is_fake, join_result["credited"],
            f" ({join_result['skip_reason']})" if join_result["skip_reason"] else "",
            inviter_stats.get("total", 0),
        )

        # Rôle-récompense : aligné sur le nouveau total de l'inviteur.
        if inviter_id is not None and join_result["credited"]:
            await sync_reward_role(guild, inviter_id, inviter_stats.get("total", 0), cfg)

        if not still_here:
            return  # inutile d'annoncer l'arrivée d'un membre déjà reparti

        # Annonce permanente "qui a invité qui" (indépendante du système de
        # récompense — postée même si inviter_id est None : le message
        # retombe alors sur un texte neutre plutôt que d'être sauté).
        await self._send_join_announce(
            guild, member, inviter_id, cfg, inviter_total=inviter_stats.get("total", 0),
        )

    @staticmethod
    def _is_fake_account(member: discord.Member) -> bool:
        """True si le compte du membre a moins de FAKE_ACCOUNT_AGE."""
        age = datetime.now(timezone.utc) - member.created_at
        return age < FAKE_ACCOUNT_AGE

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return

        guild = member.guild
        cfg = await load_invite_config(guild.id)
        if not cfg.get("enabled"):
            return

        async with self._lock_for(guild.id):
            try:
                result = await mark_left(guild.id, member.id, penalty_window=LEFT_PENALTY_WINDOW)
            except Exception:
                log.exception(
                    "[Invite] mark_left échoué (guild=%s, member=%s)", guild.id, member.id
                )
                return

        if result is None:
            return
        inviter_id, stats = result
        log.info(
            "[Invite] Leave %s (guild=%s) pénalité pour inviter=%s total=%d",
            member.id, guild.id, inviter_id, stats.get("total", 0),
        )
        await sync_reward_role(guild, inviter_id, stats.get("total", 0), cfg)

    # ------------------------------------------------------------------
    # Cycle de vie des guildes
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        """Bot (ré)invité : si le système était déjà activé, cache prêt dès
        maintenant (évite un premier join non attribué)."""
        cfg = await load_invite_config(guild.id)
        if cfg.get("enabled"):
            await self.refresh_guild(guild)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        """Bot retiré : libère la mémoire. Les données en base sont
        volontairement conservées (Paul, 2026-12-01)."""
        self.drop_guild(guild.id)
        forget_guild(guild.id)


# ----------------------------------------------------
# 🔧 Setup du cog
# ----------------------------------------------------

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(InviteListener(bot))