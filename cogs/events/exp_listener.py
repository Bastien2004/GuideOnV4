"""
cogs/events/exp_listener.py — Gain automatique d'EXP.

commands.Cog avec setup() → chargé automatiquement par _load_cogs_from_directory
(rglob récursif sur cogs/). Pas de pipeline de commande (verifier_commande /
tracker_commande) : ce sont des listeners d'évènements bruts, pas des
interactions slash.

  - on_message : +EXP par message (avec cooldown anti-spam en mémoire)
  - Vocal : +EXP proportionnel au temps passé en vocal, crédité toutes les
    VOICE_CREDIT_MINUTES minutes (et au changement de salon / à la sortie)
    au lieu d'une seule fois à la déconnexion : un redémarrage du bot ne
    fait plus perdre que quelques minutes. Au démarrage, les membres déjà en
    vocal sont repris (avant : jamais suivis tant qu'ils ne se reconnectaient pas).
  - Exclusions (/exp config) : aucun gain dans les salons / catégories exclus
    (un fil hérite de son salon), ni pour les membres ayant un rôle exclu.
  - Gains d'ARGENT par activité (/eco config → Gains, 2026-12) : même
    écouteur, même délai anti-spam de 60 s par message, mêmes minutes
    vocales et mêmes exclusions que l'EXP. Fonctionne aussi quand l'EXP est
    désactivée (et inversement).
  - Notification de level-up (Components V2), désormais une annonce
    PERMANENTE dans un salon dédié configurable (cf. _notify_level_up) —
    plus le message éphémère de 8s dans le salon d'origine (2026-09, cf.
    docstring de views/exp/levelup_view.py pour le détail du changement)
  - Rôle boost configuré par serveur (bonus en pourcentage)

Repris de la V3, stockage migré en DB (utils.managers.exp_manager) : le
verrou asyncio par guild protégeant les mutations est maintenant interne
au manager (plus de utils/exp_lock.py séparé).
"""
from __future__ import annotations

import logging
import time
from typing import Optional

import discord
from discord.ext import commands, tasks

from utils.managers.eco_manager import credit_activity, load_eco_config
from utils.managers.exp_manager import add_exp, load_exp_config, tier_name_for_level
from utils.managers.eco_shop_manager import exp_boost_multiplier
from views.exp.levelup_view import build_levelup_view

log = logging.getLogger(__name__)

MESSAGE_COOLDOWN = 60
VOICE_CREDIT_MINUTES = 5


def excluded_scope_ids(channel) -> set[int]:
    """IDs à comparer aux exclusions : le salon, son parent (fil) et sa catégorie."""
    ids = {getattr(channel, "id", None), getattr(channel, "parent_id", None), getattr(channel, "category_id", None)}
    parent = getattr(channel, "parent", None)
    if parent is not None:
        ids.add(getattr(parent, "category_id", None))
    ids.discard(None)
    return ids


def is_excluded(config: dict, member, channel) -> bool:
    """True si ce membre ne doit pas gagner d'EXP ici (salon/catégorie ou rôle exclu)."""
    excluded_channels = set(config.get("excluded_channel_ids") or [])
    if channel is not None and excluded_channels & excluded_scope_ids(channel):
        return True
    excluded_roles = set(config.get("excluded_role_ids") or [])
    return bool(excluded_roles) and any(r.id in excluded_roles for r in getattr(member, "roles", []))


class ExpListener(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # Cooldowns par serveur → {guild_id: {user_id: timestamp}}
        self._cooldowns: dict[int, dict[int, float]] = {}

        # Sessions vocales → {guild_id: {user_id: {"since": monotonic, "channel_id": int}}}
        # "since" = dernier moment crédité (le reste < 1 min est conservé).
        self._voice_sessions: dict[int, dict[int, dict]] = {}
        self.voice_tick.start()

    async def cog_unload(self) -> None:
        self.voice_tick.cancel()

    # ----------------------------------------------------
    # Vérification cooldown message
    # ----------------------------------------------------
    def _can_gain_exp(self, guild_id: int, user_id: int) -> bool:
        now = time.monotonic()
        guild_cd = self._cooldowns.setdefault(guild_id, {})
        last = guild_cd.get(user_id, 0.0)

        if now - last >= MESSAGE_COOLDOWN:
            guild_cd[user_id] = now
            return True
        return False

    # ----------------------------------------------------
    # Vérification rôle boost
    # ----------------------------------------------------
    @staticmethod
    async def _shop_boost(guild_id: int, user_id: int) -> int:
        """Boost d'EXP acheté dans la boutique économie (x1 si aucun ; jamais bloquant)."""
        try:
            return await exp_boost_multiplier(guild_id, user_id)
        except Exception:
            log.exception("[EXP] Lecture du boost boutique échouée (guild=%s, user=%s)", guild_id, user_id)
            return 1

    def _has_boost_role(self, member: discord.Member, boost_role_id: int | None) -> bool:
        if not boost_role_id:
            return False
        return any(r.id == boost_role_id for r in member.roles)

    # ----------------------------------------------------
    # Notification de level-up (annonce permanente, salon dédié)
    # ----------------------------------------------------
    async def _notify_level_up(self, guild: discord.Guild, member: discord.Member, old_level: int, new_level: int, config: dict) -> None:
        """Gestion de l'annonce de level-up."""
        
        if not config.get("levelup_announce_enabled"):
            return

        channel_id = config.get("levelup_channel_id")
        if not channel_id:
            return

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            log.warning(
                "[EXP] Salon d'annonce de level-up introuvable/invalide (guild=%s, channel_id=%s)",
                guild.id, channel_id,
            )
            return
        if guild.me is not None:
            perms = channel.permissions_for(guild.me)
            can_send = perms.send_messages_in_threads if isinstance(channel, discord.Thread) else perms.send_messages
            if not (perms.view_channel and can_send):
                log.warning("[EXP] Pas la permission d'écrire dans le salon de level-up (guild=%s, channel=%s)",
                            guild.id, channel.id)
                return

        tier = tier_name_for_level(new_level) or "Niveau"
        tier_changed = tier_name_for_level(old_level) != tier
        view = build_levelup_view(member, new_level, tier, tier_changed=tier_changed)

        try:
            # Seul le membre concerné peut être notifié.
            await channel.send(view=view, allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[member]))
        except (discord.Forbidden, discord.HTTPException):
            log.warning(
                "[EXP] Annonce de level-up impossible (guild=%s, channel=%s)", guild.id, channel.id,
            )

    # ----------------------------------------------------
    # Gain d'EXP via message
    # ----------------------------------------------------
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild:
            return
        if not message.content.strip():
            return

        guild_id = message.guild.id
        user_id = message.author.id

        config = await load_exp_config(guild_id)
        exp_on = config.get("enabled", False)
        money = await self._money_rate(guild_id, "money_per_message")
        if not exp_on and not money:
            return
        if is_excluded(config, message.author, message.channel):
            return

        # Délai anti-spam PARTAGÉ : un message rapporte l'EXP et l'argent au plus une fois par minute.
        if not self._can_gain_exp(guild_id, user_id):
            return

        if exp_on:
            base_exp = config.get("exp_per_message", 10) * await self._shop_boost(guild_id, user_id)
            await self._grant(message.guild, message.author, base_exp, config, source="message")
        if money:
            await self._grant_money(guild_id, user_id, money, kind="message")

    # ----------------------------------------------------
    # Gains d'argent (système économie)
    # ----------------------------------------------------
    @staticmethod
    async def _money_rate(guild_id: int, key: str) -> int:
        """Montant configuré dans /eco config (0 = désactivé ; jamais bloquant)."""
        try:
            return int((await load_eco_config(guild_id)).get(key) or 0)
        except Exception:
            log.exception("[EXP] Lecture de la config économie échouée (guild=%s)", guild_id)
            return 0

    @staticmethod
    async def _grant_money(guild_id: int, user_id: int, amount: int, *, kind: str) -> None:
        try:
            await credit_activity(guild_id, user_id, amount, kind=kind)
        except Exception:
            log.exception("[EXP] Gain d'argent (%s) échoué (guild=%s, user=%s)", kind, guild_id, user_id)

    async def _grant(self, guild: discord.Guild, member: discord.Member, amount: int, config: dict, *, source: str) -> None:
        """Ajoute l'EXP (bonus du rôle boost compris) et annonce un passage de niveau."""
        if amount <= 0:
            return
        has_boost = self._has_boost_role(member, config.get("boost_role_id"))
        try:
            result = await add_exp(
                guild.id, member.id, amount,
                has_boost_role=has_boost, boost_percent=config.get("boost_percent", 0),
            )
        except Exception:
            log.exception("[EXP] Échec du gain d'EXP (%s) (guild=%s, user=%s)", source, guild.id, member.id)
            return
        if result.leveled_up:
            await self._notify_level_up(guild, member, result.old_level, result.new_level, config)

    # ----------------------------------------------------
    # Gain d'EXP via vocal
    # ----------------------------------------------------
    def _start_session(self, guild_id: int, user_id: int, channel_id: int) -> None:
        self._voice_sessions.setdefault(guild_id, {})[user_id] = {"since": time.monotonic(), "channel_id": channel_id}

    async def _credit_session(self, member: discord.Member, *, end: bool = False, new_channel_id: Optional[int] = None) -> None:
        """Crédite les minutes entières écoulées depuis le dernier crédit.

        end=True : fin de session (sortie du vocal). new_channel_id : changement
        de salon (les minutes passées dans l'ancien salon sont créditées).
        """
        guild = member.guild
        sessions = self._voice_sessions.get(guild.id, {})
        session = sessions.get(member.id)
        if session is None:
            if new_channel_id is not None:
                self._start_session(guild.id, member.id, new_channel_id)
            return
        now = time.monotonic()
        minutes = int((now - session["since"]) // 60)
        channel = guild.get_channel(session["channel_id"])
        if end:
            sessions.pop(member.id, None)
        elif new_channel_id is not None:
            sessions[member.id] = {"since": now, "channel_id": new_channel_id}
        else:
            session["since"] += minutes * 60  # on garde les secondes restantes
        if minutes <= 0:
            return
        config = await load_exp_config(guild.id)
        exp_on = config.get("enabled", False)
        money = await self._money_rate(guild.id, "money_per_voice_minute")
        if (not exp_on and not money) or is_excluded(config, member, channel):
            return
        if exp_on:
            gained = minutes * config.get("exp_per_voice_minute", 2) * await self._shop_boost(guild.id, member.id)
            await self._grant(guild, member, gained, config, source="vocal")
        if money:
            await self._grant_money(guild.id, member.id, minutes * money, kind="voice")

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if member.bot:
            return
        before_id = before.channel.id if before.channel else None
        after_id = after.channel.id if after.channel else None
        if before_id == after_id:
            return  # sourdine, partage d'écran… : même salon
        if before_id is None:
            self._start_session(member.guild.id, member.id, after_id)
        elif after_id is None:
            await self._credit_session(member, end=True)
        else:
            await self._credit_session(member, new_channel_id=after_id)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Reprend les membres déjà en vocal (après un redémarrage)."""
        resumed = 0
        for guild in self.bot.guilds:
            sessions = self._voice_sessions.setdefault(guild.id, {})
            for channel in list(guild.voice_channels) + list(guild.stage_channels):
                for member in channel.members:
                    if member.bot or member.id in sessions:
                        continue
                    self._start_session(guild.id, member.id, channel.id)
                    resumed += 1
        if resumed:
            log.info("[EXP] %d membre(s) déjà en vocal repris au démarrage", resumed)

    @tasks.loop(minutes=VOICE_CREDIT_MINUTES)
    async def voice_tick(self) -> None:
        """Crédit régulier des sessions vocales + purge des délais entre messages expirés."""
        for guild_id, sessions in list(self._voice_sessions.items()):
            guild = self.bot.get_guild(guild_id)
            for user_id in list(sessions):
                member = guild.get_member(user_id) if guild else None
                if member is None or member.voice is None or member.voice.channel is None:
                    sessions.pop(user_id, None)  # parti sans évènement (coupure) : on oublie
                    continue
                try:
                    await self._credit_session(member)
                except Exception:
                    log.exception("[EXP] Crédit vocal périodique échoué (guild=%s, user=%s)", guild_id, user_id)
            if not sessions:
                self._voice_sessions.pop(guild_id, None)
        self.purge_cooldowns()

    @voice_tick.before_loop
    async def _before_voice_tick(self) -> None:
        await self.bot.wait_until_ready()

    def purge_cooldowns(self) -> int:
        """Retire les délais entre messages déjà écoulés (sinon le dictionnaire grossit sans fin)."""
        now = time.monotonic()
        removed = 0
        for guild_id in list(self._cooldowns):
            cds = self._cooldowns[guild_id]
            for user_id in [u for u, t in cds.items() if now - t >= MESSAGE_COOLDOWN]:
                del cds[user_id]
                removed += 1
            if not cds:
                del self._cooldowns[guild_id]
        return removed


# ----------------------------------------------------
# Setup du cog
# ----------------------------------------------------
async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ExpListener(bot))
