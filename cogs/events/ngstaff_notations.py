"""
cogs/events/ngstaff_notations.py — Listener du système de notations NGSTAFF.
"""

from __future__ import annotations

import discord
from discord.ext import commands, tasks

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from utils.managers.ng_nota_manager import (
    generate_notation_ranges,
    get_all_nota_operators,
    get_available_operators,
    is_past_deadline,
    is_time_now,
    list_all_nota_configs,
    load_nota_state,
    reset_nota_week,
    set_state_fields,
    toggle_availability,
)

from utils.managers.ng_nota_manager import load_nota_config as ng_load_nota_config
from utils.managers.ng_server_manager import get_server_by_guild, get_server_by_name
from utils.ng_staff_lookup import has_left, resolve_member
from views.ngstaff.nota_view import build_presence_view, build_public_nota_view

log = logging.getLogger(__name__)

PARIS_TZ = ZoneInfo("Europe/Paris")


# ============================================================
# 🧩 Class principale
# ============================================================

class NGSTAFF_NotationsListener(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._deadline_greyed: dict[str, bool] = {}
        # Dernier contenu affiché du message de présence, par serveur (cf. étape 2 bis).
        self._shown: dict[str, tuple] = {}
        self._nota_task.start()

    def cog_unload(self) -> None:
        self._nota_task.cancel()

    # ============================================================
    # 🔁 Boucle principale
    # ============================================================

    @tasks.loop(seconds=40)
    async def _nota_task(self) -> None:
        try:
            configs = await list_all_nota_configs()

        except Exception:
            log.exception("[NGSTAFF NOTATIONS] Erreur chargement des configs")
            return

        for cfg in configs:
            if not cfg.get("enabled"):
                continue

            server_name = cfg["server"]
            ng_server = get_server_by_name(server_name)
            if ng_server is None:
                log.warning("[NGSTAFF NOTATIONS] Serveur NG %r introuvable dans le cache", server_name)
                continue

            if not ng_server.active:
                continue

            try:
                await self._process_guild(cfg)
            except Exception:
                log.exception("[NGSTAFF NOTATIONS] Erreur server=%s", server_name)

    @_nota_task.before_loop
    async def _before_nota(self) -> None:
        await self.bot.wait_until_ready()

    @_nota_task.error
    async def _nota_error(self, error: Exception) -> None:
        log.exception("[NGSTAFF NOTATIONS] Erreur non gérée : %s", error)

    async def _process_guild(self, cfg: dict) -> None:
        server = cfg["server"]
        state = await load_nota_state(server)

        # ✉️ 1. Envoi message de présence
        if (
            is_time_now(cfg["send_presence_weekday"], cfg["send_presence_hour"], cfg["send_presence_minute"])
            and state["availability_message_id"] is None
            and cfg.get("channel_staff_id")
        ):
            await self._send_presence(cfg, state)
            state = await load_nota_state(server)

        # ⏳ 2. Gère la fin du temps de vote
        if (
            is_past_deadline(cfg["deadline_weekday"], cfg["deadline_hour"], cfg["deadline_minute"])
            and state.get("availability_message_id") is not None
            and state.get("public_message_id") is None
            and not self._deadline_greyed.get(server, False)
            and cfg.get("channel_staff_id")
        ):
            self._deadline_greyed[server] = True
            await self._update_presence_message(cfg, state, deadline_passed=True)

        # 🔄 2 bis. Un opérateur a été derank, banni ou a quitté le Discord : il disparaît
        # du message. Comparé à chaque passage, donc valable quel que soit le chemin
        # (/ngstaff derank, edit_stafflist, site, ban Discord…).
        elif state.get("availability_message_id") is not None and state.get("public_message_id") is None:
            closed = is_past_deadline(cfg["deadline_weekday"], cfg["deadline_hour"], cfg["deadline_minute"])
            operators, available = await self._presence_lists(server)
            if self._shown.get(server) != self._signature(operators, available, closed):
                await self._update_presence_message(cfg, state, deadline_passed=closed)

        # 📅 3. Envoi public + reset
        if (
            is_time_now(cfg["send_public_weekday"], cfg["send_public_hour"], cfg["send_public_minute"])
            and state["public_message_id"] is None
            and cfg.get("channel_public_id")
        ):
            await self._send_public_and_reset(cfg, state)

    # ============================================================
    # 📨 Helpers d'envoi
    # ============================================================

    async def _get_channel(self, channel_id: int | None) -> discord.TextChannel | None:
        """Récupère un channel par son ID."""

        if not channel_id:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.HTTPException):
                log.warning("[NGSTAFF NOTATIONS] Salon %d introuvable", channel_id)
                return None
        return channel

    def _guild(self, server: str) -> discord.Guild | None:
        """Le Discord du serveur NG (None si le bot n'y est plus)."""

        ng_server = get_server_by_name(server)
        return self.bot.get_guild(ng_server.discord_guild_id) if ng_server is not None else None

    async def _presence_lists(self, server: str) -> tuple[list[dict], list[int]]:
        """(opérateurs à afficher, présents) — sans ceux qui ne sont plus sur le Discord."""

        operators = await get_all_nota_operators(server)
        guild = self._guild(server)
        if guild is not None:
            operators = [op for op in operators if not has_left(guild, op["discord_id"])]
        ids = {op["discord_id"] for op in operators}
        return operators, [i for i in await get_available_operators(server) if i in ids]

    @staticmethod
    def _signature(operators: list[dict], available: list[int], closed: bool) -> tuple:
        return (tuple((op["discord_id"], op["label"], op["skin_head_emoji"]) for op in operators),
                tuple(sorted(available)), closed)

    async def _absent_ids(self, server: str, ids: list[int]) -> set[int]:
        """Parmi `ids`, ceux qui ont vraiment quitté le Discord (vérifié auprès de Discord).

        Si Discord ne répond pas, la personne est gardée : une panne ne doit pas
        retirer un opérateur du tirage.
        """

        guild = self._guild(server)
        if guild is None or guild.unavailable:
            return set()
        absent: set[int] = set()
        for discord_id in ids:
            try:
                if await resolve_member(guild, discord_id) is None:
                    absent.add(discord_id)
            except discord.HTTPException:
                log.warning("[NGSTAFF NOTATIONS] Vérification impossible de %s, gardé | server=%s", discord_id, server)
        return absent

    async def _send_log(self, cfg: dict, msg: str) -> None:
        """Envoie un message de log après envoi public des notations."""

        channel = await self._get_channel(cfg.get("channel_logs_id"))
        if channel:
            try:
                await channel.send(f"🛡️ **[LOG NOTATIONS NGSTAFF]** {msg}",
                                   allowed_mentions=discord.AllowedMentions.none())

            except discord.HTTPException:
                pass

    async def _send_presence(self, cfg: dict, state: dict) -> None:
        """Envoie le message de présence."""

        server = cfg["server"]
        channel = await self._get_channel(cfg["channel_staff_id"])
        if channel is None:
            return

        operators, available = await self._presence_lists(server)
        view = build_presence_view(operators, available, deadline_passed=False, operator_role_id=cfg.get("operator_role_id"))

        try:
            msg = await channel.send(view=view)

        except discord.HTTPException:
            log.exception("[NGSTAFF NOTATIONS] Erreur envoi présence | server=%s", server)
            return

        await set_state_fields(
            server,
            availability_message_id=msg.id,
            public_message_id=None,
        )
        self._deadline_greyed[server] = False
        self._shown[server] = self._signature(operators, available, False)
        log.info("[NGSTAFF NOTATIONS] Message de présence envoyé | server=%s", server)

    async def _send_public_and_reset(self, cfg: dict, state: dict) -> None:
        """Envoie le message public et réinitialise la semaine de notation."""

        server = cfg["server"]
        channel = await self._get_channel(cfg["channel_public_id"])
        if channel is None:
            return

        # 🚫 Écartés du tirage : a voté présent, mais n'est plus opérateur ou plus sur le Discord.
        operators = await get_all_nota_operators(server)
        ops_by_id = {op["discord_id"]: op for op in operators}
        voted = await get_available_operators(server)
        absent = await self._absent_ids(server, [i for i in voted if i in ops_by_id])
        ecartes = [f"**{ops_by_id[i]['label']}** (plus sur le Discord)" for i in voted if i in absent]
        ecartes += [f"<@{i}> (plus opérateur)" for i in voted if i not in ops_by_id]
        if ecartes:
            await self._send_log(cfg, "🚫 Écarté(s) de la répartition : " + ", ".join(ecartes) + ".")

        assignments = await generate_notation_ranges(server, cfg.get("countries_count", 238), absent)

        if not assignments:
            await self._send_log(cfg, "⚠️ Aucun opérateur disponible — envoi annulé.")
            await set_state_fields(server, public_message_id=-1)
            await reset_nota_week(server, [])
            return

        date_str = datetime.now(PARIS_TZ).strftime("%d/%m/%Y")

        view = build_public_nota_view(
            date_str, assignments, ops_by_id,
            cfg.get("url_country_lookup"),
            cfg.get("role_id"),
        )

        try:
            msg = await channel.send(view=view)

        except discord.HTTPException:
            log.exception("[NGSTAFF NOTATIONS] Erreur envoi public | server=%s", server)

            await self._send_log(cfg, "**Erreur** lors de l'envoi du **message public**.")
            return

        await set_state_fields(server, public_message_id=msg.id, assigned_ranges=json.dumps(assignments))
        await self._send_log(cfg, f"✅ Notations publiées (semaine du {date_str}, {len(assignments)} opérateur(s)).")

        log.info("[NGSTAFF NOTATIONS] Envoi public OK | server=%s", server)

        await reset_nota_week(server, assignments)

    async def _update_presence_message(self, cfg: dict, state: dict, deadline_passed: bool = False) -> None:
        """Rafraîchit le message de présence. Grise le bouton si deadline_passed."""

        server = cfg["server"]
        msg_id = state.get("availability_message_id")
        if not msg_id:
            return
        channel = await self._get_channel(cfg.get("channel_staff_id"))
        if channel is None:
            return
        operators, available = await self._presence_lists(server)
        signature = self._signature(operators, available, deadline_passed)
        try:
            msg = await channel.fetch_message(msg_id)
        except discord.NotFound:
            self._shown[server] = signature     # message supprimé : inutile de le chercher à chaque passage
            return
        except discord.HTTPException:
            return

        view = build_presence_view(operators, available, deadline_passed=deadline_passed, operator_role_id=cfg.get("operator_role_id"))
        try:
            await msg.edit(view=view)
            self._shown[server] = signature
        except discord.HTTPException:
            log.warning("[NOTATIONS] Impossible de mettre à jour le message de présence | server=%s", server)

    # ============================================================
    # 🔘 Bouton de présence
    # ============================================================

    @commands.Cog.listener("on_interaction")
    async def on_presence_toggle(self, interaction: discord.Interaction) -> None:

        if interaction.type != discord.InteractionType.component:
            return
        
        if interaction.data.get("custom_id") != "notation_presence_toggle":
            return

        guild_id = interaction.guild_id
        if guild_id is None:
            return

        ng_server = get_server_by_guild(guild_id)
        if ng_server is None:
            return
        
        server = ng_server.name

        cfg = await ng_load_nota_config(server)

        if not cfg.get("enabled"):
            return await interaction.response.send_message("❌ Le système de notations est désactivé.", ephemeral=True)

        operators = await get_all_nota_operators(server)
        op_ids = {op["discord_id"] for op in operators}

        if interaction.user.id not in op_ids:
            return await interaction.response.send_message("❌ Vous n'êtes pas configuré comme opérateur.", ephemeral=True)

        if is_past_deadline(cfg["deadline_weekday"], cfg["deadline_hour"], cfg["deadline_minute"]):
            return await interaction.response.send_message("⛔ Les votes sont désormais terminés.", ephemeral=True)

        state = await load_nota_state(server)
        if state["availability_message_id"] is None:
            return await interaction.response.send_message("❌ Aucune session de notation active.", ephemeral=True)

        try:
            await interaction.response.defer(ephemeral=True)

        except (discord.NotFound, discord.HTTPException):
            return

        is_available, status = await toggle_availability(server, interaction.user.id)
        await self._update_presence_message(cfg, state)

        await interaction.followup.send(f"✔️ Votre statut a été mis à jour : **{status}**.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NGSTAFF_NotationsListener(bot))