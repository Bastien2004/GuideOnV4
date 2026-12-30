"""
cogs/api/api_dashboard.py — API Dashboard (configuration des serveurs depuis le site).

Permet de configurer depuis le site les mêmes systèmes que sur Discord :
Ticket · Automod · Bienvenue · Rôle réaction · Giveaway · Expérience ·
Media link · Join to create · Auto-rôle · Anniversaires · Économie ·
Boutique (économie) · Piège anti-raid (HoneyPot) · Logs de modération.

Ajouts proposés par le site (2026-12-04) — repérés par « [AJOUT SITE] » :
- Économie : chaque modification faite depuis le site est journalisée dans le
  salon des logs économie (comme /eco config).
- Boutique : GET/POST/PATCH/DELETE des articles (/eco articles), mêmes règles
  et mêmes logs que sur Discord.
- Giveaway : condition `min_account_age_days`, participations bonus par rôle,
  modification du prix / du nombre de gagnants, prolonger / réduire,
  reroll, liste des participants (Gold+). La fin anticipée passe par
  `close_giveaway(..., actor_id=...)` pour être journalisée.

────────────────────────────────────────────────────────────
🔐 Modèle de sécurité
────────────────────────────────────────────────────────────
1. Le site (backend, jamais le navigateur) appelle cette API avec le token
   Bearer existant (`API_TOKEN`) — même protection que les autres routes.
2. Le site fait la connexion Discord (OAuth2) lui-même, puis envoie l'identité
   vérifiée de l'utilisateur dans le header `X-Discord-User-Id`.
3. Pour CHAQUE requête sur un serveur, le bot revérifie lui-même, avec ses
   propres données Discord, que l'utilisateur est Administrateur ou
   propriétaire du serveur (règle identique à `utils/perm_admin.is_admin`)
   et que le bot est bien présent sur ce serveur.
   → Même si le site se trompe, un non-admin n'obtient jamais l'accès.
4. Les mêmes garde-fous que sur Discord s'appliquent : ban du bot,
   commandes en maintenance, limites Gold+, hiérarchie des rôles,
   permissions du bot dans les salons.
5. Toute ressource ciblée par id (panel, giveaway, déclencheur, règle…)
   est vérifiée comme appartenant bien au serveur de l'URL (anti-IDOR).
6. Limitation de débit par utilisateur (pas par IP : le site partage la sienne).

────────────────────────────────────────────────────────────
🧵 Thread / event loop
────────────────────────────────────────────────────────────
L'API tourne dans un thread séparé (cf. `run_api_server`). Toute la logique
est donc réexécutée sur la boucle du bot (`_run`) : les appels Discord
(`channel.send`, `create_voice_channel`…) et les verrous des managers restent
sur la bonne boucle asyncio.

────────────────────────────────────────────────────────────
🔢 Identifiants Discord
────────────────────────────────────────────────────────────
Les snowflakes dépassent 2^53 : JavaScript les arrondirait. Toutes les
réponses renvoient donc les ids sous forme de chaînes ("123…"), et les
requêtes acceptent indifféremment chaîne ou entier.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any, Awaitable, Callable, Literal, TypeVar

import discord
import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from cogs.api.base import app, limiter, require_token
from utils.boutique.gold_manager import is_gold
from utils.managers import bot_ban_manager
from utils.managers import bienvenue_manager as bienvenue_mgr
from utils.managers import exp_manager as exp_mgr
from utils.managers import giveaway_manager as gw
from utils.managers import join_to_create_manager as jtc
from utils.managers import medialink_manager as ml
from utils.managers import mod_automod_antiflood_manager as am_flood
from utils.managers import mod_automod_antifullcaps_manager as am_caps
from utils.managers import mod_automod_antilink_manager as am_antilink
from utils.managers import mod_automod_antispam_emoji_manager as am_emoji
from utils.managers import mod_automod_antispam_mention_manager as am_mention
from utils.managers import mod_automod_antispam_msg_manager as am_spam
from utils.managers import mod_automod_banword_manager as am_banword
from utils.managers import mod_automod_general_manager as am_general
from utils.managers import mod_automod_nolink_manager as am_nolink
from utils.managers import reaction_role_manager as rr
from utils.managers import ticket_manager as tm
from utils.managers.command_toggle_manager import is_command_enabled
from utils.ticket_limits import (
    MAX_STAFF_ROLES_PER_PANEL,
    PANEL_MESSAGE_MAX_LENGTH,
    PANEL_TITLE_MAX_LENGTH,
)
from utils.managers import autorole_manager as autorole_mgr
from utils.managers import birthday_manager as birthday_mgr
from utils.managers import eco_manager as eco_mgr
from utils.managers import eco_shop_manager as shop_mgr  # [AJOUT SITE]
from utils.managers import honeypot_manager as honeypot_mgr
from utils.managers import mod_log_manager as modlog_mgr

log = logging.getLogger(__name__)

T = TypeVar("T")


# ============================================================
# 🔢 Snowflakes + réponse JSON sûre pour JavaScript
# ============================================================

_JS_MAX_SAFE_INT = 2**53 - 1


def _snowflake_in(v: Any) -> int:
    """Accepte "123" ou 123 → int. Refuse tout le reste."""
    if isinstance(v, bool):
        raise ValueError("Identifiant Discord invalide.")
    if isinstance(v, str):
        v = v.strip()
        if not v.isdigit():
            raise ValueError("Identifiant Discord invalide.")
        v = int(v)
    if not isinstance(v, int) or v <= 0 or v >= 2**63:
        raise ValueError("Identifiant Discord invalide.")
    return v


Snowflake = Annotated[int, BeforeValidator(_snowflake_in)]


def _js_safe(obj: Any) -> Any:
    """Convertit récursivement les entiers > 2^53 en chaînes."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return str(obj) if abs(obj) > _JS_MAX_SAFE_INT else obj
    if isinstance(obj, dict):
        return {k: _js_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_js_safe(v) for v in obj]
    return obj


class _SafeJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return super().render(_js_safe(content))


router = APIRouter(
    prefix="/dashboard",
    tags=["dashboard"],
    dependencies=[Depends(require_token)],
    default_response_class=_SafeJSONResponse,
)


class _Body(BaseModel):
    """Base des corps de requête : champs inconnus refusés (pas d'erreur silencieuse)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


_MSG_LINK_ERR = ("Ce lien pointe vers un message Discord, pas vers l'image : "
                 "clic droit sur l'image → Copier le lien (ou utilisez un lien Imgur).")


def _fail(status: int, message: str) -> "HTTPException":
    return HTTPException(status_code=status, detail=message)


def _changes(payload: BaseModel) -> dict:
    """Champs réellement envoyés (permet de distinguer « absent » de « null »)."""
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise _fail(422, "Aucun champ à modifier.")
    return data


# ============================================================
# 🧵 Exécution sur la boucle du bot
# ============================================================

def _bot() -> Any:
    bot = getattr(app.state, "bot", None)
    if bot is None or not bot.is_ready():
        raise _fail(503, "Le bot est en cours de démarrage, réessayez dans un instant.")
    return bot


async def _run(coro: Awaitable[T], *, timeout: float = 30.0) -> T:
    """Exécute `coro` sur la boucle du bot et attend le résultat."""
    loop = _bot().loop
    if asyncio.get_running_loop() is loop:
        return await asyncio.wait_for(coro, timeout)
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), timeout)
    except asyncio.TimeoutError:
        future.cancel()
        raise _fail(504, "Le bot a mis trop de temps à répondre.")


def _on_bot_loop(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """Décorateur : le corps du handler s'exécute sur la boucle du bot."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> T:
        return await _run(fn(*args, **kwargs))

    return wrapper


# ============================================================
# 🚦 Limitation de débit (par utilisateur)
# ============================================================

_RATE_WINDOW = 60.0
_RATE_READ = 240
_RATE_WRITE = 60
_rate_hits: dict[tuple[int, bool], deque[float]] = defaultdict(deque)


def _rate_limit(user_id: int, write: bool) -> None:
    now = time.monotonic()
    hits = _rate_hits[(user_id, write)]
    while hits and now - hits[0] > _RATE_WINDOW:
        hits.popleft()
    if len(hits) >= (_RATE_WRITE if write else _RATE_READ):
        raise _fail(429, "Trop de requêtes, réessayez dans quelques instants.")
    hits.append(now)

    if len(_rate_hits) > 5000:  # ménage
        for key in [k for k, v in _rate_hits.items() if not v or now - v[-1] > _RATE_WINDOW]:
            _rate_hits.pop(key, None)


# ============================================================
# 🔐 Authentification + autorisation
# ============================================================

async def current_user_id(
    request: Request,
    x_discord_user_id: str | None = Header(default=None, alias="X-Discord-User-Id"),
) -> int:
    """Identité de l'utilisateur du site (id Discord vérifié par le site via OAuth2)."""
    raw = (x_discord_user_id or "").strip()
    if not raw.isdigit() or not 15 <= len(raw) <= 20:
        raise _fail(401, "Header X-Discord-User-Id manquant ou invalide.")
    user_id = int(raw)
    _rate_limit(user_id, write=request.method not in ("GET", "HEAD", "OPTIONS"))
    return user_id


def _is_admin(guild: discord.Guild, member: discord.Member) -> bool:
    """Même règle que utils/perm_admin.is_admin : Administrateur ou propriétaire."""
    return member.guild_permissions.administrator or member.id == guild.owner_id


@dataclass
class GuildCtx:
    bot: Any
    guild: discord.Guild
    member: discord.Member
    user_id: int

    @property
    def gid(self) -> int:
        return self.guild.id


async def _resolve_guild(guild_id: int, user_id: int, command: str | None) -> GuildCtx:
    bot = _bot()

    banned, _reason = await bot_ban_manager.is_banned(user_id)
    if banned:
        raise _fail(403, "Vous êtes banni du bot.")

    guild = bot.get_guild(guild_id)
    member = None
    if guild is not None:
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except (discord.NotFound, discord.HTTPException):
                member = None

    # Même message dans tous les cas : ne révèle pas si le bot est sur le serveur.
    if guild is None or member is None or not _is_admin(guild, member):
        raise _fail(403, "Accès refusé : il faut être Administrateur d'un serveur où le bot est présent.")

    if command and not await is_command_enabled(command):
        raise _fail(503, "Cette fonctionnalité est temporairement en maintenance.")

    return GuildCtx(bot=bot, guild=guild, member=member, user_id=user_id)


def guild_access(command: str | None = None):
    """Dépendance : l'utilisateur est admin du serveur `guild_id` de l'URL."""

    async def dependency(guild_id: int, user_id: int = Depends(current_user_id)) -> GuildCtx:
        return await _run(_resolve_guild(guild_id, user_id, command))

    return dependency


# ============================================================
# ✅ Validateurs Discord (salons / rôles)
# ============================================================

_PERM_LABELS = {
    "view_channel": "Voir le salon",
    "send_messages": "Envoyer des messages",
    "read_message_history": "Lire l'historique",
    "add_reactions": "Ajouter des réactions",
    "manage_channels": "Gérer les salons",
    "manage_roles": "Gérer les rôles",
    "embed_links": "Intégrer des liens",
}


def _check_perms(channel: discord.abc.GuildChannel, ctx: GuildCtx, perms: tuple[str, ...]) -> None:
    me = ctx.guild.me
    if me is None:
        raise _fail(503, "Le bot n'est pas prêt sur ce serveur.")
    granted = channel.permissions_for(me)
    missing = [_PERM_LABELS.get(p, p) for p in perms if not getattr(granted, p)]
    if missing:
        raise _fail(422, f"Le bot n'a pas les permissions requises dans #{channel.name} : {', '.join(missing)}.")


def _text_channel(
    ctx: GuildCtx,
    channel_id: int,
    *,
    label: str = "Salon",
    perms: tuple[str, ...] = ("view_channel", "send_messages"),
) -> discord.TextChannel:
    channel = ctx.guild.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        raise _fail(422, f"{label} : salon textuel introuvable sur ce serveur.")
    _check_perms(channel, ctx, perms)
    return channel


def _category(ctx: GuildCtx, category_id: int, *, label: str = "Catégorie") -> discord.CategoryChannel:
    category = ctx.guild.get_channel(category_id)
    if not isinstance(category, discord.CategoryChannel):
        raise _fail(422, f"{label} : catégorie introuvable sur ce serveur.")
    _check_perms(category, ctx, ("view_channel", "manage_channels"))
    return category


def _role(ctx: GuildCtx, role_id: int, *, label: str = "Rôle", assignable: bool = False,
          current: int | None = None) -> discord.Role:
    """assignable : le bot DONNERA ce rôle → mêmes règles que dans les menus Discord.

    current : rôle déjà enregistré. S'il ne change pas (le site renvoie toute la
    configuration), un administrateur moins haut placé peut modifier le reste.
    """
    role = ctx.guild.get_role(role_id)
    if role is None:
        raise _fail(422, f"{label} : rôle introuvable sur ce serveur.")
    if role.is_default():
        raise _fail(422, f"{label} : le rôle @everyone ne peut pas être utilisé ici.")
    if assignable:
        if role.is_bot_managed() or role.is_integration() or role.managed:
            raise _fail(422, f"{label} : ce type de rôle (bot/intégration) ne peut pas être attribué.")
        me = ctx.guild.me
        if me is None or role.position >= me.top_role.position:
            raise _fail(422, f"{label} : ce rôle est au-dessus ou au niveau de celui du bot dans la hiérarchie.")
        if role.id == current:
            return role
        # Le bot donne avec SES permissions : sans ces contrôles, un administrateur
        # pouvait faire distribuer (et recevoir) un rôle plus haut que le sien.
        from utils.invite_rewards import dangerous_permissions
        from utils.role_safety import actor_role_problem
        if actor_role_problem(ctx.member, role) is not None:
            raise _fail(422, f"{label} : ce rôle est au-dessus ou au niveau de votre rôle le plus haut.")
        dangerous = dangerous_permissions(role)
        if dangerous:
            raise _fail(422, f"{label} : ce rôle donne des permissions sensibles ({', '.join(dangerous)}).")
    return role


def _opt_text_channel(ctx: GuildCtx, value: int | None, label: str) -> int | None:
    return None if value is None else _text_channel(ctx, value, label=label).id


def _opt_role(ctx: GuildCtx, value: int | None, label: str) -> int | None:
    return None if value is None else _role(ctx, value, label=label).id


def _require_gold(ctx: GuildCtx, what: str) -> None:
    if not is_gold(ctx.gid):
        raise _fail(403, f"{what} est une fonctionnalité réservée aux serveurs Gold+.")


async def _best_effort_delete_message(guild: discord.Guild, channel_id: int | None, message_id: int | None) -> None:
    if not channel_id or not message_id:
        return
    channel = guild.get_channel(channel_id)
    if channel is None:
        return
    try:
        await channel.get_partial_message(message_id).delete()
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


# ============================================================
# 🏠 Serveurs / ressources / aperçu
# ============================================================

@router.get("/guilds")
async def list_my_guilds(user_id: int = Depends(current_user_id)):
    """Serveurs que l'utilisateur peut configurer (admin + bot présent). Liste de gauche du site."""

    async def work() -> dict:
        bot = _bot()
        banned, _ = await bot_ban_manager.is_banned(user_id)
        if banned:
            raise _fail(403, "Vous êtes banni du bot.")

        guilds = []
        for guild in bot.guilds:
            member = guild.get_member(user_id)
            if member is None or not _is_admin(guild, member):
                continue
            guilds.append({
                "id": guild.id,
                "name": guild.name,
                "icon_url": guild.icon.url if guild.icon else None,
                "member_count": guild.member_count or 0,
                "is_owner": guild.owner_id == user_id,
                "is_gold": is_gold(guild.id),
            })
        guilds.sort(key=lambda g: g["name"].lower())
        return {"guilds": guilds}

    return await _run(work())


@router.get("/guilds/{guild_id}/resources")
@_on_bot_loop
async def guild_resources(ctx: GuildCtx = Depends(guild_access())):
    """Salons et rôles du serveur : alimente les menus déroulants du site."""
    guild = ctx.guild
    me = guild.me
    bot_top = me.top_role.position if me else 0

    def category_name(channel: discord.abc.GuildChannel) -> str | None:
        return channel.category.name if getattr(channel, "category", None) else None

    return {
        "text_channels": [
            {"id": c.id, "name": c.name, "category": category_name(c), "position": c.position}
            for c in guild.text_channels
        ],
        "voice_channels": [
            {"id": c.id, "name": c.name, "category": category_name(c), "position": c.position}
            for c in guild.voice_channels
        ],
        "categories": [{"id": c.id, "name": c.name, "position": c.position} for c in guild.categories],
        "roles": [
            {
                "id": r.id,
                "name": r.name,
                "color": r.color.value,
                "position": r.position,
                "managed": r.managed,
                "assignable": not (r.is_default() or r.managed or r.position >= bot_top),
            }
            for r in sorted(guild.roles, key=lambda r: -r.position)
            if not r.is_default()
        ],
    }


@router.get("/guilds/{guild_id}/overview")
@_on_bot_loop
async def guild_overview(ctx: GuildCtx = Depends(guild_access())):
    """Résumé de l'état des systèmes (pastilles de la barre latérale)."""
    gid = ctx.gid

    panels = await tm.list_panels(gid)
    bienvenue = await bienvenue_mgr.load_bienvenue_config(gid)
    autorole = await autorole_mgr.load_autorole_config(gid)
    birthday = await birthday_mgr.load_birthday_config(gid)
    honeypot = await honeypot_mgr.load_config(gid)
    mod_logs = await modlog_mgr.load_log_config(gid)
    exp = await exp_mgr.load_exp_config(gid)
    rr_messages = await rr.obtenir_tous_messages(gid)
    giveaways = await gw.get_active_giveaways(gid)
    triggers = await jtc.list_triggers(gid)
    connections = await ml.list_connections(gid)
    automod_flags = {
        "banword": (await am_banword.load_config(gid)).get("enabled", False),
        "nolink": (await am_nolink.load_config(gid)).get("enabled", False),
        "antilink": (await am_antilink.load_config(gid)).get("enabled", False),
        "antifullcaps": (await am_caps.load_config(gid)).get("enabled", False),
        "antiflood": (await am_flood.load_config(gid)).get("enabled", False),
        "antispam_msg": (await am_spam.load_config(gid)).get("enabled", False),
        "antispam_emoji": (await am_emoji.load_config(gid)).get("enabled", False),
        "antispam_mention": (await am_mention.load_config(gid)).get("enabled", False),
    }

    return {
        "guild": {"id": gid, "name": ctx.guild.name, "is_gold": is_gold(gid)},
        "systems": {
            "ticket": {"configured": bool(panels), "panels": len(panels)},
            "automod": {"configured": any(automod_flags.values()), "enabled": automod_flags},
            "bienvenue": {"configured": bool(bienvenue.get("system_active"))},
            "role_reaction": {"configured": bool(rr_messages), "messages": len(rr_messages)},
            "giveaway": {"configured": bool(giveaways), "active": len(giveaways)},
            "exp": {"configured": bool(exp.get("enabled"))},
            "medialink": {"configured": bool(connections), "connections": len(connections)},
            "join_to_create": {"configured": bool(triggers), "triggers": len(triggers)},
            "auto_role": {"configured": bool(autorole.get("auto_role_active"))},
            "birthday": {"configured": bool(birthday.get("enabled"))},
            "eco": {"configured": True},
            "honeypot": {"configured": bool(honeypot.get("enabled") and honeypot.get("channel_id"))},
            "mod_logs": {"configured": bool(
                (mod_logs.get("selected_pack") and mod_logs.get("log_channel_id")) or mod_logs.get("mod_action_channel_id")
            )},
        },
    }


# ============================================================
# 👋 BIENVENUE
# ============================================================

class BienvenueUpdate(_Body):
    system_active: bool | None = None
    arrive_active: bool | None = None
    depart_active: bool | None = None
    arrive_channel_id: Snowflake | None = None
    depart_channel_id: Snowflake | None = None
    arrive_message: str | None = Field(default=None, min_length=1, max_length=2000)
    depart_message: str | None = Field(default=None, min_length=1, max_length=2000)
    arrive_format: Literal["embed", "text"] | None = None
    depart_format: Literal["embed", "text"] | None = None
    arrive_image_url: str | None = Field(default=None, max_length=500)
    depart_image_url: str | None = Field(default=None, max_length=500)


@router.get("/guilds/{guild_id}/bienvenue")
@_on_bot_loop
async def bienvenue_get(ctx: GuildCtx = Depends(guild_access("config_bienvenue"))):
    from views.bienvenue.config_view import VARIABLES_FULL

    return {
        "config": await bienvenue_mgr.load_bienvenue_config(ctx.gid),
        "is_gold": is_gold(ctx.gid),
        "variables": [{"name": n, "description": d} for n, d in VARIABLES_FULL],
    }


@router.put("/guilds/{guild_id}/bienvenue")
@_on_bot_loop
async def bienvenue_update(payload: BienvenueUpdate, ctx: GuildCtx = Depends(guild_access("config_bienvenue"))):
    from utils.bienvenue_render import is_discord_message_link, is_valid_image_url

    data = _changes(payload)

    for kind in ("arrive", "depart"):
        key = f"{kind}_channel_id"
        if key in data and data[key] is not None:
            # Format embed + image par défaut : il faut aussi « Intégrer des liens » et « Joindre des fichiers ».
            data[key] = _text_channel(ctx, data[key], label=f"Salon {kind}",
                                      perms=("view_channel", "send_messages", "embed_links", "attach_files")).id

        key = f"{kind}_image_url"
        if key in data:
            url = (data[key] or "").strip()
            if url:
                _require_gold(ctx, "L'image personnalisée")
                if is_discord_message_link(url):
                    raise _fail(422, _MSG_LINK_ERR)
                if not is_valid_image_url(url):
                    raise _fail(422, "URL d'image invalide (formats .png .jpg .gif .webp, ou lien Discord/Imgur).")
            data[key] = url or None

        for key in (f"{kind}_message", f"{kind}_format"):
            if key in data and data[key] is None:
                raise _fail(422, f"{key} ne peut pas être vide.")

    return {"config": await bienvenue_mgr.save_bienvenue_config(ctx.gid, data)}


@router.post("/guilds/{guild_id}/bienvenue/reset")
@_on_bot_loop
async def bienvenue_reset(ctx: GuildCtx = Depends(guild_access("config_bienvenue"))):
    return {"config": await bienvenue_mgr.reset_bienvenue_config(ctx.gid)}

# ============================================================
# 🏷️ AUTO-RÔLE
# ============================================================

class AutoRoleUpdate(_Body):
    auto_role_active: bool | None = None
    role_id_1: Snowflake | None = None
    role_id_2: Snowflake | None = None
    role_id_3: Snowflake | None = None


@router.get("/guilds/{guild_id}/autorole")
@_on_bot_loop
async def autorole_get(ctx: GuildCtx = Depends(guild_access("config_autorole"))):
    return {"config": await autorole_mgr.load_autorole_config(ctx.gid), "is_gold": is_gold(ctx.gid)}


@router.put("/guilds/{guild_id}/autorole")
@_on_bot_loop
async def autorole_update(payload: AutoRoleUpdate, ctx: GuildCtx = Depends(guild_access("config_autorole"))):
    data = _changes(payload)

    if "auto_role_active" in data and data["auto_role_active"] is None:
        raise _fail(422, "auto_role_active ne peut pas être null.")

    current = await autorole_mgr.load_autorole_config(ctx.gid)
    for i in (1, 2, 3):
        key = f"role_id_{i}"
        if key in data and data[key] is not None:
            # le bot doit pouvoir donner ce rôle : pas @everyone, pas un rôle de bot, et sous le rôle du bot
            # (ni permissions sensibles, ni rôle plus haut que celui de l'administrateur : cf. _role)
            data[key] = _role(ctx, data[key], label=f"Rôle automatique {i}", assignable=True,
                              current=current.get(key)).id

    if data.get("role_id_3"):
        _require_gold(ctx, "Le 3e rôle automatique")

    return {"config": await autorole_mgr.save_autorole_config(ctx.gid, data)}


@router.post("/guilds/{guild_id}/autorole/reset")
@_on_bot_loop
async def autorole_reset(ctx: GuildCtx = Depends(guild_access("config_autorole"))):
    return {"config": await autorole_mgr.reset_autorole_config(ctx.gid)}

# ============================================================
# 🎂 ANNIVERSAIRES
# ============================================================

class BirthdayUpdate(_Body):
    enabled: bool | None = None
    channel_id: Snowflake | None = None
    role_id: Snowflake | None = None


@router.get("/guilds/{guild_id}/birthday")
@_on_bot_loop
async def birthday_get(ctx: GuildCtx = Depends(guild_access("birthday_config"))):
    return {"config": await birthday_mgr.load_birthday_config(ctx.gid)}


@router.put("/guilds/{guild_id}/birthday")
@_on_bot_loop
async def birthday_update(payload: BirthdayUpdate, ctx: GuildCtx = Depends(guild_access("birthday_config"))):
    from utils.birthday import strip_birthday_role

    data = _changes(payload)

    old_role_id = (await birthday_mgr.load_birthday_config(ctx.gid)).get("role_id")

    if "enabled" in data and data["enabled"] is None:
        raise _fail(422, "enabled ne peut pas être null.")
    if "channel_id" in data:
        data["channel_id"] = _opt_text_channel(ctx, data["channel_id"], "Salon d'annonce")
    if "role_id" in data and data["role_id"] is not None:
        # mêmes règles que /birthday config
        data["role_id"] = _role(ctx, data["role_id"], label="Rôle anniversaire", assignable=True,
                                current=old_role_id).id

    cfg = await birthday_mgr.save_birthday_config(ctx.gid, data)

    # comme views/birthday/config_view.py : si le rôle change ou est retiré, on l'enlève aux membres fêtés
    if old_role_id and "role_id" in data and data["role_id"] != old_role_id:
        await strip_birthday_role(ctx.guild, old_role_id)

    return {"config": cfg}


@router.post("/guilds/{guild_id}/birthday/reset")
@_on_bot_loop
async def birthday_reset(ctx: GuildCtx = Depends(guild_access("birthday_config"))):
    from utils.birthday import strip_birthday_role

    old_role_id = (await birthday_mgr.load_birthday_config(ctx.gid)).get("role_id")
    cfg = await birthday_mgr.reset_birthday_config(ctx.gid)
    if old_role_id:
        await strip_birthday_role(ctx.guild, old_role_id)
    return {"config": cfg}


# ============================================================
# 💰 ÉCONOMIE
# ============================================================

class EcoUpdate(_Body):
    daily_amount: int | None = Field(default=None, ge=1, le=1_000_000)  # même plafond que views/eco/config_view.py
    leaderboard_enabled: bool | None = None
    currency_name: str | None = None      # validé par eco_mgr.normalize_currency_name
    currency_symbol: str | None = None    # validé par eco_mgr.normalize_currency_symbol
    log_channel_id: Snowflake | None = None  # null = logs économie désactivés
    pay_enabled: bool | None = None          # /eco pay
    # Gains par activité (mêmes règles que l'EXP) : 0 = désactivé.
    money_per_message: int | None = Field(default=None, ge=0, le=eco_mgr.MAX_ACTIVITY_GAIN)
    money_per_voice_minute: int | None = Field(default=None, ge=0, le=eco_mgr.MAX_ACTIVITY_GAIN)
    # Personnalisation du /eco shop (/eco config_shop). null ou "" = GuideOn.
    shop_title: str | None = Field(default=None, max_length=100)
    shop_description: str | None = Field(default=None, max_length=1000)
    shop_color: str | None = Field(default=None, max_length=7)      # "#5865F2"
    shop_image_url: str | None = Field(default=None, max_length=512)  # Gold+


@router.get("/guilds/{guild_id}/eco")
@_on_bot_loop
async def eco_get(ctx: GuildCtx = Depends(guild_access("eco_config"))):
    return {"config": await eco_mgr.load_eco_config(ctx.gid)}


@router.put("/guilds/{guild_id}/eco")
@_on_bot_loop
async def eco_update(payload: EcoUpdate, ctx: GuildCtx = Depends(guild_access("eco_config"))):
    data = _changes(payload)
    for key in ("daily_amount", "leaderboard_enabled", "currency_name", "currency_symbol", "pay_enabled",
                "money_per_message", "money_per_voice_minute"):
        if key in data and data[key] is None:
            raise _fail(422, f"{key} ne peut pas être null.")
    for key in ("shop_title", "shop_description"):
        if key in data:
            value = (data[key] or "").strip()
            data[key] = (" ".join(value.split()) if key == "shop_title" else value) or None
    if "shop_color" in data:
        from views.eco.config_shop_view import parse_color
        try:
            data["shop_color"] = parse_color(data["shop_color"] or "")
        except ValueError as exc:
            raise _fail(422, str(exc).replace("`", ""))
    if data.get("shop_image_url"):
        _require_gold(ctx, "L'image de la boutique")
        from utils.bienvenue_render import is_discord_message_link, is_valid_image_url
        if is_discord_message_link(data["shop_image_url"]):
            raise _fail(422, "shop_image_url : " + _MSG_LINK_ERR)
        if not is_valid_image_url(data["shop_image_url"].strip()):
            raise _fail(422, "shop_image_url : lien https vers une image (Discord, Imgur, .png, .jpg, .jpeg, .gif, .webp).")
        data["shop_image_url"] = data["shop_image_url"].strip()
    elif "shop_image_url" in data:
        data["shop_image_url"] = None
    try:
        if "currency_name" in data:
            data["currency_name"] = eco_mgr.normalize_currency_name(data["currency_name"])
        if "currency_symbol" in data:
            data["currency_symbol"] = eco_mgr.normalize_currency_symbol(
                data["currency_symbol"], guild_emojis=ctx.guild.emojis, get_emoji=ctx.bot.get_emoji,
            )
    except eco_mgr.EcoError as exc:
        raise _fail(422, str(exc).replace("**", ""))
    if "log_channel_id" in data:
        data["log_channel_id"] = _opt_text_channel(ctx, data["log_channel_id"], "Salon des logs économie")

    old = await eco_mgr.load_eco_config(ctx.gid)  # [AJOUT SITE] pour journaliser ce qui change vraiment
    cfg = await eco_mgr.save_eco_config(ctx.gid, data)
    await _log_eco_changes(ctx, old, cfg)
    return {"config": cfg}


@router.post("/guilds/{guild_id}/eco/reset")
@_on_bot_loop
async def eco_reset(ctx: GuildCtx = Depends(guild_access("eco_config"))):
    cfg = await eco_mgr.reset_eco_config(ctx.gid)
    await _eco_log(ctx, "**Configuration réinitialisée** depuis le site (les soldes ne sont pas touchés).")  # [AJOUT SITE]
    return {"config": cfg}


# [AJOUT SITE] Journalisation des réglages modifiés depuis le site -----------

_ECO_LABELS = {
    "daily_amount": "Montant du daily",
    "leaderboard_enabled": "Classement",
    "currency_name": "Nom de la monnaie",
    "currency_symbol": "Symbole de la monnaie",
    "log_channel_id": "Salon des logs",
    "pay_enabled": "Dons (/eco pay)",
    "money_per_message": "Gain par message",
    "money_per_voice_minute": "Gain par minute en vocal",
    "shop_title": "Titre de la boutique",
    "shop_description": "Description de la boutique",
    "shop_color": "Couleur de la boutique",
    "shop_image_url": "Image de la boutique",
}


def _eco_value(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "activé" if value else "désactivé"
    if key == "log_channel_id":
        return f"<#{value}>" if value else "aucun"
    if key == "currency_name":
        return discord.utils.escape_markdown(str(value))
    if key in ("shop_title", "shop_description"):
        if not value:
            return "texte GuideOn"
        text = discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))
        return text if len(text) <= 100 else text[:99] + "…"
    if key == "shop_color":
        return f"#{value:06X}" if value is not None else "par défaut"
    if key == "shop_image_url":
        return "ajoutée" if value else "retirée"
    return str(value)


async def _eco_log(ctx: GuildCtx, change: str) -> None:
    """Même journal que /eco config ; une erreur de log ne fait jamais échouer la requête."""
    try:
        from utils.managers.eco_log_manager import log_config_change
        await log_config_change(ctx.guild, ctx.user_id, f"{change}\n-# Depuis le site")
    except Exception:
        log.exception("[DASHBOARD] Log économie impossible guild=%s", ctx.gid)


async def _log_eco_changes(ctx: GuildCtx, old: dict, new: dict) -> None:
    lines = [
        f"**{label}** : {_eco_value(key, new.get(key))}"
        for key, label in _ECO_LABELS.items()
        if old.get(key) != new.get(key)
    ]
    if lines:
        await _eco_log(ctx, "\n".join(lines))


# ============================================================
# 🛒 BOUTIQUE (économie) — [AJOUT SITE]
# Mêmes règles que /eco articles (views/eco/articles_view.py) :
# article créé MASQUÉ, publication seulement s'il est complet,
# rôle vendable (shop_role_problem), limites 15 / 25 (Gold+).
# ============================================================

ShopItemType = Literal["role", "temp_role", "item", "boost"]
ShopBoostTarget = Literal["daily", "exp"]


class ShopItemCreate(_Body):
    type: ShopItemType
    name: str = Field(min_length=1, max_length=shop_mgr.NAME_MAX)
    price: int = Field(ge=1, le=shop_mgr.MAX_PRICE)
    description: str | None = Field(default=None, max_length=shop_mgr.DESCRIPTION_MAX)
    emoji: str | None = Field(default=None, max_length=100)
    duration_seconds: int | None = Field(default=None, ge=60, le=365 * 86400)  # rôle temporaire / boost
    role_id: Snowflake | None = None                                           # rôle / rôle temporaire
    boost_target: ShopBoostTarget | None = None                                # boost


class ShopItemUpdate(_Body):
    name: str | None = Field(default=None, min_length=1, max_length=shop_mgr.NAME_MAX)
    description: str | None = Field(default=None, max_length=shop_mgr.DESCRIPTION_MAX)  # null / "" = retirer
    emoji: str | None = Field(default=None, max_length=100)                              # null / "" = retirer
    price: int | None = Field(default=None, ge=1, le=shop_mgr.MAX_PRICE)
    role_id: Snowflake | None = None
    duration_seconds: int | None = Field(default=None, ge=60, le=365 * 86400)
    multiplier: int | None = Field(default=None, ge=2, le=5)
    boost_target: ShopBoostTarget | None = None
    usable: bool | None = None
    stock: int | None = Field(default=None, ge=0, le=shop_mgr.MAX_STOCK)                # null = illimité
    per_member_limit: int | None = Field(default=None, ge=1, le=shop_mgr.MAX_PER_MEMBER)  # null = sans limite
    required_role_id: Snowflake | None = None                                             # null = tout le monde
    enabled: bool | None = None                                                           # publier / masquer


_SHOP_NOT_NULL = ("name", "price", "usable", "enabled", "boost_target", "multiplier", "duration_seconds")


def _shop_fail(exc: Exception) -> HTTPException:
    return _fail(422, str(exc).replace("**", "").replace("-# ", "").replace("➥ ", ""))


def _shop_role(ctx: GuildCtx, role_id: int, label: str, *, check_actor: bool = True) -> int:
    """Rôle vendu : mêmes refus que sur Discord (everyone, géré, trop haut, permissions sensibles)."""
    role = ctx.guild.get_role(role_id)
    problem = shop_mgr.shop_role_problem(ctx.guild, role)
    if problem is None and check_actor:
        # Comme sur Discord : on ne choisit pas un rôle plus haut que le sien.
        from utils.role_safety import actor_role_problem
        problem = actor_role_problem(ctx.member, role)
    if problem:
        raise _fail(422, f"{label} : {problem.replace('**', '').replace('-# ', '')}")
    return role_id


def _shop_item_label(item: dict) -> str:
    name = discord.utils.escape_markdown(item["name"])
    return f"{item['emoji']} **{name}**" if item.get("emoji") else f"**{name}**"


async def _shop_log(ctx: GuildCtx, change: str) -> None:
    try:
        from utils.managers.eco_log_manager import log_shop_change
        await log_shop_change(ctx.guild, ctx.user_id, f"{change}\n-# Depuis le site")
    except Exception:
        log.exception("[DASHBOARD] Log boutique impossible guild=%s", ctx.gid)


@router.get("/guilds/{guild_id}/eco/shop")
@_on_bot_loop
async def shop_get(ctx: GuildCtx = Depends(guild_access("eco_articles"))):
    items = await shop_mgr.list_items(ctx.gid)
    for item in items:
        item["problem"] = shop_mgr.item_problem(item)  # ce qui manque pour publier (None si complet)
    return {
        "items": items,
        "limits": {
            "max_items": shop_mgr.max_items(ctx.gid),
            "max_items_gold": shop_mgr.MAX_ITEMS_GOLD,
            "name_max": shop_mgr.NAME_MAX,
            "description_max": shop_mgr.DESCRIPTION_MAX,
            "max_price": shop_mgr.MAX_PRICE,
            "max_stock": shop_mgr.MAX_STOCK,
            "max_per_member": shop_mgr.MAX_PER_MEMBER,
            "min_duration_seconds": int(shop_mgr.MIN_DURATION.total_seconds()),
            "max_duration_seconds": int(shop_mgr.MAX_DURATION.total_seconds()),
        },
        "types": [{"key": k, "label": v[0], "emoji": v[1]} for k, v in shop_mgr.TYPE_LABELS.items()],
        "boost_targets": [{"key": k, "label": v[0], "emoji": v[1], "description": v[2]} for k, v in shop_mgr.BOOST_TARGETS.items()],
        "multipliers": list(shop_mgr.MULTIPLIERS),
        "is_gold": is_gold(ctx.gid),
    }


@router.post("/guilds/{guild_id}/eco/shop/items", status_code=201)
@_on_bot_loop
async def shop_item_create(payload: ShopItemCreate, ctx: GuildCtx = Depends(guild_access("eco_articles"))):
    try:
        name = shop_mgr.normalize_name(payload.name)
        description = shop_mgr.normalize_description(payload.description)
        emoji = shop_mgr.normalize_emoji(payload.emoji, guild_emojis=ctx.guild.emojis, get_emoji=ctx.bot.get_emoji)
    except eco_mgr.EcoError as exc:
        raise _shop_fail(exc)

    role_id = None
    if payload.type in ("role", "temp_role") and payload.role_id is not None:
        role_id = _shop_role(ctx, payload.role_id, "Rôle vendu")
    duration = payload.duration_seconds if payload.type in ("temp_role", "boost") else None

    try:
        item = await shop_mgr.create_item(
            ctx.gid, type_=payload.type, name=name, price=payload.price, description=description,
            emoji=emoji, duration_seconds=duration, role_id=role_id,
            boost_target=payload.boost_target if payload.type == "boost" else None,
        )
    except eco_mgr.EcoError as exc:
        raise _shop_fail(exc)

    await _shop_log(ctx, f"**Article créé** : {_shop_item_label(item)} (masqué)")
    item["problem"] = shop_mgr.item_problem(item)
    return {"item": item}


@router.patch("/guilds/{guild_id}/eco/shop/items/{item_id}")
@_on_bot_loop
async def shop_item_update(item_id: int, payload: ShopItemUpdate, ctx: GuildCtx = Depends(guild_access("eco_articles"))):
    existing = await shop_mgr.get_item(ctx.gid, item_id)
    if existing is None:
        raise _fail(404, "Article introuvable sur ce serveur.")

    data = _changes(payload)
    for key in _SHOP_NOT_NULL:
        if key in data and data[key] is None:
            raise _fail(422, f"{key} ne peut pas être null.")

    try:
        if "name" in data:
            data["name"] = shop_mgr.normalize_name(data["name"])
        if "description" in data:
            data["description"] = shop_mgr.normalize_description(data["description"])
        if "emoji" in data:
            data["emoji"] = shop_mgr.normalize_emoji(data["emoji"], guild_emojis=ctx.guild.emojis, get_emoji=ctx.bot.get_emoji)
    except eco_mgr.EcoError as exc:
        raise _shop_fail(exc)

    if "role_id" in data:
        if existing["type"] not in ("role", "temp_role"):
            raise _fail(422, "Seuls les articles « Rôle » et « Rôle temporaire » donnent un rôle.")
        if data["role_id"] is not None:
            data["role_id"] = _shop_role(ctx, data["role_id"], "Rôle vendu")
    if "required_role_id" in data and data["required_role_id"] is not None:
        data["required_role_id"] = _role(ctx, data["required_role_id"], label="Rôle requis pour acheter").id
    if "duration_seconds" in data and existing["type"] not in ("temp_role", "boost"):
        raise _fail(422, "Seuls les rôles temporaires et les boosts ont une durée.")
    if ("multiplier" in data or "boost_target" in data) and existing["type"] != "boost":
        raise _fail(422, "Le multiplicateur et la cible ne concernent que les boosts.")
    if "usable" in data and existing["type"] != "item":
        raise _fail(422, "« Utilisable » ne concerne que les objets.")

    # Publier : le rôle vendu doit toujours être attribuable (comme le bouton « Publier » sur Discord).
    if data.get("enabled") and existing["type"] in ("role", "temp_role"):
        role_id = data.get("role_id", existing.get("role_id"))
        if role_id:
            _shop_role(ctx, role_id, "Rôle vendu", check_actor="role_id" in data)

    try:
        item = await shop_mgr.update_item(ctx.gid, item_id, **data)
    except eco_mgr.EcoError as exc:
        raise _shop_fail(exc)

    if "enabled" in data and data["enabled"] != existing["enabled"]:
        change = "**Article publié**" if data["enabled"] else "**Article masqué**"
    else:
        change = "Modifié : " + ", ".join(sorted(data))
    await _shop_log(ctx, f"{_shop_item_label(item)} · {change}")
    item["problem"] = shop_mgr.item_problem(item)
    return {"item": item}


@router.delete("/guilds/{guild_id}/eco/shop/items/{item_id}")
@_on_bot_loop
async def shop_item_delete(item_id: int, ctx: GuildCtx = Depends(guild_access("eco_articles"))):
    deleted = await shop_mgr.delete_item(ctx.gid, item_id)
    if deleted is None:
        raise _fail(404, "Article introuvable sur ce serveur.")
    await _shop_log(ctx, f"**Article supprimé** : {_shop_item_label(deleted)}")
    return {"deleted": item_id}


# ============================================================
# 🍯 PIÈGE ANTI-RAID (HoneyPot)
# ============================================================

class HoneypotToggle(_Body):
    enabled: bool


class HoneypotRole(_Body):
    role_id: Snowflake


class HoneypotMember(_Body):
    user_id: Snowflake


def _honeypot_channel(ctx: GuildCtx, cfg: dict) -> discord.TextChannel | None:
    channel_id = cfg.get("channel_id")
    channel = ctx.guild.get_channel(channel_id) if channel_id else None
    return channel if isinstance(channel, discord.TextChannel) else None


@router.get("/guilds/{guild_id}/honeypot")
@_on_bot_loop
async def honeypot_get(ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    return {"config": await honeypot_mgr.load_config(ctx.gid)}


@router.patch("/guilds/{guild_id}/honeypot")
@_on_bot_loop
async def honeypot_toggle(payload: HoneypotToggle, ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    cfg = await honeypot_mgr.load_config(ctx.gid)
    if payload.enabled and _honeypot_channel(ctx, cfg) is None:
        raise _fail(422, "Crée d'abord le salon-piège.")
    return {"config": await honeypot_mgr.set_enabled(ctx.gid, payload.enabled)}


@router.post("/guilds/{guild_id}/honeypot/channel")
@_on_bot_loop
async def honeypot_channel_create(ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    # même logique que PiegeConfigView._on_create_channel (views/mod/piege_config_view.py)
    from views.mod.piege_config_view import CHANNEL_NAME, build_warning_view, get_piege_banner_file

    cfg = await honeypot_mgr.load_config(ctx.gid)
    if _honeypot_channel(ctx, cfg) is not None:
        raise _fail(409, "Un salon-piège existe déjà sur ce serveur.")

    me = ctx.guild.me
    if me is None:
        raise _fail(503, "Le bot n'est pas prêt sur ce serveur.")
    if not me.guild_permissions.manage_channels:
        raise _fail(422, "Le bot n'a pas la permission « Gérer les salons » sur ce serveur.")

    overwrites = {
        ctx.guild.default_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
        ),
        me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            manage_channels=True, manage_messages=True,
        ),
    }

    try:
        channel = await ctx.guild.create_text_channel(
            name=CHANNEL_NAME, position=0, overwrites=overwrites,
            reason=f"Configuration HoneyPot par {ctx.member} (dashboard)",
        )
    except discord.Forbidden:
        raise _fail(422, "Permissions insuffisantes pour créer le salon-piège.")
    except discord.HTTPException:
        raise _fail(502, "Erreur Discord lors de la création du salon-piège.")

    banner_file = get_piege_banner_file()
    warning_view = build_warning_view(ctx.guild.name, attach_banner=banner_file is not None)
    try:
        if banner_file is not None:
            await channel.send(view=warning_view, file=banner_file)
        else:
            await channel.send(view=warning_view)
    except (discord.Forbidden, discord.HTTPException):
        log.warning("[API PIEGE] Avertissement non envoyé guild=%s channel=%s", ctx.gid, channel.id)

    await honeypot_mgr.set_channel(ctx.gid, channel.id)
    return {"config": await honeypot_mgr.set_enabled(ctx.gid, True)}


@router.delete("/guilds/{guild_id}/honeypot/channel")
@_on_bot_loop
async def honeypot_channel_delete(ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    cfg = await honeypot_mgr.load_config(ctx.gid)
    channel = _honeypot_channel(ctx, cfg)
    if channel is not None:
        try:
            await channel.delete(reason=f"Suppression HoneyPot par {ctx.member} (dashboard)")
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.warning("[API PIEGE] Suppression salon échouée guild=%s channel=%s erreur=%s", ctx.gid, channel.id, exc)

    await honeypot_mgr.set_channel(ctx.gid, None)
    return {"config": await honeypot_mgr.set_enabled(ctx.gid, False)}


@router.post("/guilds/{guild_id}/honeypot/ignored-roles")
@_on_bot_loop
async def honeypot_role_add(payload: HoneypotRole, ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    role = _role(ctx, payload.role_id, label="Rôle exempté")
    return {"config": await honeypot_mgr.add_ignored_role(ctx.gid, role.id)}


@router.delete("/guilds/{guild_id}/honeypot/ignored-roles/{role_id}")
@_on_bot_loop
async def honeypot_role_remove(role_id: int, ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    return {"config": await honeypot_mgr.remove_ignored_role(ctx.gid, role_id)}


@router.post("/guilds/{guild_id}/honeypot/ignored-members")
@_on_bot_loop
async def honeypot_member_add(payload: HoneypotMember, ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    return {"config": await honeypot_mgr.add_ignored_member(ctx.gid, payload.user_id)}


@router.delete("/guilds/{guild_id}/honeypot/ignored-members/{user_id}")
@_on_bot_loop
async def honeypot_member_remove(user_id: int, ctx: GuildCtx = Depends(guild_access("mod_piege"))):
    return {"config": await honeypot_mgr.remove_ignored_member(ctx.gid, user_id)}

# ============================================================
# 📋 LOGS DE MODÉRATION (réglages uniquement : salons + pack)
# ============================================================

class ModLogUpdate(_Body):
    log_channel_id: Snowflake | None = None
    mod_action_channel_id: Snowflake | None = None
    selected_pack: Literal["stagiaire", "chercheur", "espion"] | None = None


_LOG_CHANNEL_PERMS = ("view_channel", "send_messages", "embed_links")  # les logs partent en embed


def _mod_log_packs() -> list[dict]:
    """Packs cumulatifs (même catalogue que /mod logs) : libellé, Gold+ requis, évènements couverts."""
    return [
        {
            "key": key,
            "emoji": modlog_mgr.PACK_LABELS[key][0],
            "label": modlog_mgr.PACK_LABELS[key][1],
            "gold": key in modlog_mgr.GOLD_REQUIRED_PACKS,
            "events": [
                modlog_mgr.EVENT_CATALOG[e][1]
                for e in modlog_mgr.EVENT_CATALOG
                if e in modlog_mgr.PACK_EVENTS[key]
            ],
        }
        for key in modlog_mgr.PACK_KEYS
    ]


@router.get("/guilds/{guild_id}/mod-logs")
@_on_bot_loop
async def mod_logs_get(ctx: GuildCtx = Depends(guild_access("config_logs"))):
    return {
        "config": await modlog_mgr.load_log_config(ctx.gid),
        "is_gold": is_gold(ctx.gid),
        "packs": _mod_log_packs(),
    }


@router.put("/guilds/{guild_id}/mod-logs")
@_on_bot_loop
async def mod_logs_update(payload: ModLogUpdate, ctx: GuildCtx = Depends(guild_access("config_logs"))):
    data = _changes(payload)

    for key, label in (("log_channel_id", "Salon des logs"), ("mod_action_channel_id", "Salon des actions de modération")):
        if key in data and data[key] is not None:
            data[key] = _text_channel(ctx, data[key], label=label, perms=_LOG_CHANNEL_PERMS).id

    if "selected_pack" in data:
        # mêmes règles que /mod logs : pack connu, « Espion » réservé aux serveurs Gold+
        try:
            await modlog_mgr.set_pack(ctx.gid, data.pop("selected_pack"))
        except modlog_mgr.LogConfigError as exc:
            raise _fail(403 if "Gold+" in exc.message else 422, exc.message.replace("**", ""))

    cfg = await modlog_mgr.save_log_config(ctx.gid, data) if data else await modlog_mgr.load_log_config(ctx.gid)
    return {"config": cfg}


@router.post("/guilds/{guild_id}/mod-logs/reset")
@_on_bot_loop
async def mod_logs_reset(ctx: GuildCtx = Depends(guild_access("config_logs"))):
    return {"config": await modlog_mgr.save_log_config(ctx.gid, dict(modlog_mgr.DEFAULT_LOG_CONFIG))}

# ============================================================
# ⭐ EXPÉRIENCE
# ============================================================

class ExpUpdate(_Body):
    enabled: bool | None = None
    exp_per_message: int | None = Field(default=None, ge=0, le=1000)
    exp_per_voice_minute: int | None = Field(default=None, ge=0, le=1000)
    boost_role_id: Snowflake | None = None
    boost_percent: int | None = Field(default=None, ge=0, le=500)
    levelup_announce_enabled: bool | None = None
    levelup_channel_id: Snowflake | None = None
    # Salons / catégories et rôles sans gain d'EXP (liste complète, remplace l'existante).
    excluded_channel_ids: list[Snowflake] | None = Field(default=None, max_length=exp_mgr.MAX_EXCLUDED_CHANNELS)
    excluded_role_ids: list[Snowflake] | None = Field(default=None, max_length=exp_mgr.MAX_EXCLUDED_ROLES)
    # Salon des logs EXP (/exp gestion + configuration), distinct des logs de modération. null = désactivé.
    log_channel_id: Snowflake | None = None
    # Style de la carte /exp level — Gold+ uniquement. null = style par défaut (Noël pour l'instant).
    card_style: Literal["classic", "christmas", "minimal_dark"] | None = None


_EXP_EXCLUDABLE_CHANNELS = (
    discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel, discord.CategoryChannel,
)

_EXP_LABELS = {
    "enabled": "Statut",
    "exp_per_message": "EXP par message",
    "exp_per_voice_minute": "EXP par minute en vocal",
    "boost_role_id": "Rôle boost",
    "boost_percent": "Bonus du rôle boost (%)",
    "levelup_announce_enabled": "Annonce de montée de niveau",
    "levelup_channel_id": "Salon d'annonce",
    "log_channel_id": "Salon des logs",
    "excluded_channel_ids": "Salons exclus",
    "excluded_role_ids": "Rôles exclus",
    "card_style": "Style de la carte",
}


def _exp_value(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "activé" if value else "désactivé"
    if key in ("levelup_channel_id", "log_channel_id"):
        return f"<#{value}>" if value else "aucun"
    if key == "boost_role_id":
        return f"<@&{value}>" if value else "aucun"
    if key == "excluded_channel_ids":
        return ", ".join(f"<#{i}>" for i in value) or "aucun"
    if key == "excluded_role_ids":
        return ", ".join(f"<@&{i}>" for i in value) or "aucun"
    if key == "card_style":
        return value or "par défaut"
    return str(value)


async def _exp_log(ctx: GuildCtx, change: str, *, cfg: dict | None = None) -> None:
    """Même journal que /exp config ; une erreur de log ne fait jamais échouer la requête."""
    try:
        from utils.managers.exp_log_manager import log_config_change
        await log_config_change(ctx.guild, ctx.user_id, f"{change}\n-# Depuis le site", cfg=cfg)
    except Exception:
        log.exception("[DASHBOARD] Log EXP impossible guild=%s", ctx.gid)


@router.get("/guilds/{guild_id}/exp")
@_on_bot_loop
async def exp_get(ctx: GuildCtx = Depends(guild_access("exp_config"))):
    return {"config": await exp_mgr.load_exp_config(ctx.gid)}


@router.put("/guilds/{guild_id}/exp")
@_on_bot_loop
async def exp_update(payload: ExpUpdate, ctx: GuildCtx = Depends(guild_access("exp_config"))):
    data = _changes(payload)

    for key in ("enabled", "exp_per_message", "exp_per_voice_minute", "boost_percent", "levelup_announce_enabled",
                "excluded_channel_ids", "excluded_role_ids"):
        if key in data and data[key] is None:
            raise _fail(422, f"{key} ne peut pas être null.")

    if "boost_role_id" in data:
        data["boost_role_id"] = _opt_role(ctx, data["boost_role_id"], "Rôle boost")
    if "levelup_channel_id" in data:
        data["levelup_channel_id"] = _opt_text_channel(ctx, data["levelup_channel_id"], "Salon des level-up")
    if "log_channel_id" in data:
        data["log_channel_id"] = _opt_text_channel(ctx, data["log_channel_id"], "Salon des logs EXP")
    if "card_style" in data:
        _require_gold(ctx, "Le style de la carte /exp level")
    if "excluded_channel_ids" in data:
        ids = list(dict.fromkeys(data["excluded_channel_ids"]))
        for cid in ids:
            if not isinstance(ctx.guild.get_channel(cid), _EXP_EXCLUDABLE_CHANNELS):
                raise _fail(422, f"Salon exclu : salon ou catégorie {cid} introuvable sur ce serveur.")
        data["excluded_channel_ids"] = ids
    if "excluded_role_ids" in data:
        data["excluded_role_ids"] = [_role(ctx, rid, label="Rôle exclu").id for rid in dict.fromkeys(data["excluded_role_ids"])]

    # Annonce activée = salon obligatoire (sinon l'option paraît active mais n'annonce rien).
    current = await exp_mgr.load_exp_config(ctx.gid)
    channel_after = data["levelup_channel_id"] if "levelup_channel_id" in data else current.get("levelup_channel_id")
    announce_after = data.get("levelup_announce_enabled", current.get("levelup_announce_enabled", False))
    if announce_after and not channel_after:
        if data.get("levelup_announce_enabled"):
            raise _fail(422, "levelup_announce_enabled : choisissez d'abord un salon des level-up (levelup_channel_id).")
        data["levelup_announce_enabled"] = False  # salon retiré → annonce coupée, comme dans /exp config

    new = await exp_mgr.save_exp_config(ctx.gid, data)
    lines = [
        f"**{label}** : {_exp_value(key, new.get(key))}"
        for key, label in _EXP_LABELS.items()
        if current.get(key) != new.get(key)
    ]
    if lines:
        # Logs désactivés par cette requête : le message part dans l'ancien salon.
        await _exp_log(ctx, "\n".join(lines), cfg=new if new.get("log_channel_id") else current)
    return {"config": new}


@router.post("/guilds/{guild_id}/exp/reset")
@_on_bot_loop
async def exp_reset(ctx: GuildCtx = Depends(guild_access("exp_config"))):
    old = await exp_mgr.load_exp_config(ctx.gid)
    new = await exp_mgr.reset_exp_config(ctx.gid)
    await _exp_log(ctx, "**Configuration réinitialisée** (valeurs par défaut)", cfg=old)
    return {"config": new}


# ============================================================
# 🛡️ AUTOMOD
# ============================================================

AUTOMOD = "mod_config"


class AutomodGeneralUpdate(_Body):
    alert_channel_id: Snowflake | None = None
    staff_role_id: Snowflake | None = None
    notify_in_channel: bool | None = None
    notification_window_seconds: int | None = Field(default=None, ge=am_general.WINDOW_MIN, le=am_general.WINDOW_MAX)


class AutomodToggle(_Body):
    enabled: bool


class AutomodFullcapsUpdate(_Body):
    enabled: bool | None = None
    min_length: int | None = Field(default=None, ge=1, le=500)
    ratio_pct: int | None = Field(default=None, ge=10, le=100)


class AutomodFloodUpdate(_Body):
    enabled: bool | None = None
    min_length: int | None = Field(default=None, ge=5, le=500)
    ratio_pct: int | None = Field(default=None, ge=5, le=60)


class AutomodSpamMsgUpdate(_Body):
    enabled: bool | None = None
    window_seconds: int | None = Field(default=None, ge=2, le=120)
    max_messages: int | None = Field(default=None, ge=2, le=20)


class AutomodEmojiUpdate(_Body):
    enabled: bool | None = None
    max_emoji: int | None = Field(default=None, ge=1, le=50)


class AutomodMentionUpdate(_Body):
    enabled: bool | None = None
    max_mentions: int | None = Field(default=None, ge=1, le=30)


class AutomodNolinkUpdate(_Body):
    enabled: bool | None = None
    bypass_gif: bool | None = None


class WordBody(_Body):
    word: str = Field(min_length=1, max_length=100)


class ExtensionBody(_Body):
    extension: str = Field(min_length=1, max_length=20)


class ChannelBody(_Body):
    channel_id: Snowflake


def _with_pct(cfg: dict, key: str) -> dict:
    out = dict(cfg)
    if key in out and out[key] is not None:
        out["ratio_pct"] = int(round(float(out[key]) * 100))
    return out


async def _automod_snapshot(gid: int) -> dict:
    return {
        "general": await am_general.load_general(gid),
        "banword": {**await am_banword.load_config(gid), "words": await am_banword.list_words(gid)},
        "nolink": {**await am_nolink.load_config(gid), "whitelist_channel_ids": await am_nolink.list_whitelist(gid)},
        "antilink": {**await am_antilink.load_config(gid), "extensions": await am_antilink.list_extensions(gid)},
        "antifullcaps": _with_pct(await am_caps.load_config(gid), "ratio_threshold"),
        "antiflood": _with_pct(await am_flood.load_config(gid), "min_vowel_ratio"),
        "antispam_msg": await am_spam.load_config(gid),
        "antispam_emoji": await am_emoji.load_config(gid),
        "antispam_mention": await am_mention.load_config(gid),
    }


@router.get("/guilds/{guild_id}/automod")
@_on_bot_loop
async def automod_get(ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    return await _automod_snapshot(ctx.gid)


@router.put("/guilds/{guild_id}/automod/general")
@_on_bot_loop
async def automod_general_update(payload: AutomodGeneralUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    if "alert_channel_id" in data:
        data["alert_channel_id"] = _opt_text_channel(ctx, data["alert_channel_id"], "Salon d'alertes")
    if "staff_role_id" in data:
        data["staff_role_id"] = _opt_role(ctx, data["staff_role_id"], "Rôle staff")
    for key in ("notify_in_channel", "notification_window_seconds"):
        if key in data and data[key] is None:
            raise _fail(422, f"{key} ne peut pas être null.")
    return await am_general.save_general(ctx.gid, **data)


@router.put("/guilds/{guild_id}/automod/banword")
@_on_bot_loop
async def automod_banword_toggle(payload: AutomodToggle, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    return await am_banword.set_enabled(ctx.gid, payload.enabled)


@router.post("/guilds/{guild_id}/automod/banword/words")
@_on_bot_loop
async def automod_banword_add(payload: WordBody, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    if not await am_banword.add_word(ctx.gid, payload.word):
        raise _fail(409, "Ce mot est déjà dans la liste.")
    return {"words": await am_banword.list_words(ctx.gid)}


@router.delete("/guilds/{guild_id}/automod/banword/words")
@_on_bot_loop
async def automod_banword_remove(word: str, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    if not await am_banword.remove_word(ctx.gid, word):
        raise _fail(404, "Ce mot n'est pas dans la liste.")
    return {"words": await am_banword.list_words(ctx.gid)}


@router.post("/guilds/{guild_id}/automod/banword/words/clear")
@_on_bot_loop
async def automod_banword_clear(ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    return {"removed": await am_banword.clear_words(ctx.gid), "words": []}


@router.put("/guilds/{guild_id}/automod/nolink")
@_on_bot_loop
async def automod_nolink_update(payload: AutomodNolinkUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    if data.get("enabled") is not None:
        await am_nolink.set_enabled(ctx.gid, data["enabled"])
    if data.get("bypass_gif") is not None:
        await am_nolink.set_bypass_gif(ctx.gid, data["bypass_gif"])
    return {**await am_nolink.load_config(ctx.gid), "whitelist_channel_ids": await am_nolink.list_whitelist(ctx.gid)}


@router.post("/guilds/{guild_id}/automod/nolink/whitelist")
@_on_bot_loop
async def automod_nolink_whitelist_add(payload: ChannelBody, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    channel = ctx.guild.get_channel(payload.channel_id)
    if channel is None or isinstance(channel, discord.CategoryChannel):
        raise _fail(422, "Salon introuvable sur ce serveur.")
    if not await am_nolink.add_channel(ctx.gid, channel.id):
        raise _fail(409, "Ce salon est déjà dans la liste blanche.")
    return {"whitelist_channel_ids": await am_nolink.list_whitelist(ctx.gid)}


@router.delete("/guilds/{guild_id}/automod/nolink/whitelist/{channel_id}")
@_on_bot_loop
async def automod_nolink_whitelist_remove(channel_id: int, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    if not await am_nolink.remove_channel(ctx.gid, channel_id):
        raise _fail(404, "Ce salon n'est pas dans la liste blanche.")
    return {"whitelist_channel_ids": await am_nolink.list_whitelist(ctx.gid)}


@router.put("/guilds/{guild_id}/automod/antilink")
@_on_bot_loop
async def automod_antilink_toggle(payload: AutomodToggle, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    await am_antilink.set_enabled(ctx.gid, payload.enabled)
    return {**await am_antilink.load_config(ctx.gid), "extensions": await am_antilink.list_extensions(ctx.gid)}


_EXTENSION_RE = re.compile(r"^\.?[a-z0-9]{1,19}$")


@router.post("/guilds/{guild_id}/automod/antilink/extensions")
@_on_bot_loop
async def automod_antilink_ext_add(payload: ExtensionBody, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    if not _EXTENSION_RE.match(payload.extension.lower()):
        raise _fail(422, "Extension invalide (lettres et chiffres uniquement, ex: exe).")
    if not await am_antilink.add_extension(ctx.gid, payload.extension):
        raise _fail(409, "Cette extension est déjà bloquée.")
    return {"extensions": await am_antilink.list_extensions(ctx.gid)}


@router.delete("/guilds/{guild_id}/automod/antilink/extensions")
@_on_bot_loop
async def automod_antilink_ext_remove(extension: str, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    if not await am_antilink.remove_extension(ctx.gid, extension):
        raise _fail(404, "Cette extension n'est pas dans la liste.")
    return {"extensions": await am_antilink.list_extensions(ctx.gid)}


@router.post("/guilds/{guild_id}/automod/antilink/extensions/clear")
@_on_bot_loop
async def automod_antilink_ext_clear(ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    return {"removed": await am_antilink.clear_extensions(ctx.gid), "extensions": await am_antilink.list_extensions(ctx.gid)}


def _reject_nulls(data: dict) -> None:
    for key, value in data.items():
        if value is None:
            raise _fail(422, f"{key} ne peut pas être null.")


@router.put("/guilds/{guild_id}/automod/antifullcaps")
@_on_bot_loop
async def automod_fullcaps_update(payload: AutomodFullcapsUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    _reject_nulls(data)
    if "ratio_pct" in data:
        data["ratio_threshold"] = data.pop("ratio_pct") / 100.0
    return _with_pct(await am_caps.save_config(ctx.gid, **data), "ratio_threshold")


@router.put("/guilds/{guild_id}/automod/antiflood")
@_on_bot_loop
async def automod_flood_update(payload: AutomodFloodUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    _reject_nulls(data)
    if "ratio_pct" in data:
        data["min_vowel_ratio"] = data.pop("ratio_pct") / 100.0
    return _with_pct(await am_flood.save_config(ctx.gid, **data), "min_vowel_ratio")


@router.put("/guilds/{guild_id}/automod/antispam_msg")
@_on_bot_loop
async def automod_spam_msg_update(payload: AutomodSpamMsgUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    _reject_nulls(data)
    return await am_spam.save_config(ctx.gid, **data)


@router.put("/guilds/{guild_id}/automod/antispam_emoji")
@_on_bot_loop
async def automod_spam_emoji_update(payload: AutomodEmojiUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    _reject_nulls(data)
    return await am_emoji.save_config(ctx.gid, **data)


@router.put("/guilds/{guild_id}/automod/antispam_mention")
@_on_bot_loop
async def automod_spam_mention_update(payload: AutomodMentionUpdate, ctx: GuildCtx = Depends(guild_access(AUTOMOD))):
    data = _changes(payload)
    _reject_nulls(data)
    return await am_mention.save_config(ctx.gid, **data)


# ============================================================
# 🎫 TICKET
# ============================================================

class TicketPanelCreate(_Body):
    title: str = Field(min_length=1, max_length=PANEL_TITLE_MAX_LENGTH)
    panel_message: str = Field(min_length=1, max_length=PANEL_MESSAGE_MAX_LENGTH)
    channel_id: Snowflake                      # salon où le panel est posté
    ticket_category_id: Snowflake
    transcript_channel_id: Snowflake
    staff_roles: list[Snowflake] = Field(min_length=1, max_length=MAX_STAFF_ROLES_PER_PANEL)
    closed_category_id: Snowflake | None = None
    backup_category_id: Snowflake | None = None
    panel_emoji: str | None = Field(default=None, max_length=64)
    panel_image_url: str | None = Field(default=None, max_length=512)
    ping_role_id: Snowflake | None = None
    role_ban_ticket_id: Snowflake | None = None


class TicketPanelUpdate(_Body):
    title: str | None = Field(default=None, min_length=1, max_length=PANEL_TITLE_MAX_LENGTH)
    panel_message: str | None = Field(default=None, min_length=1, max_length=PANEL_MESSAGE_MAX_LENGTH)
    channel_id: Snowflake | None = None
    ticket_category_id: Snowflake | None = None
    transcript_channel_id: Snowflake | None = None
    staff_roles: list[Snowflake] | None = Field(default=None, min_length=1, max_length=MAX_STAFF_ROLES_PER_PANEL)
    closed_category_id: Snowflake | None = None
    backup_category_id: Snowflake | None = None
    panel_emoji: str | None = Field(default=None, max_length=64)
    panel_image_url: str | None = Field(default=None, max_length=512)
    ping_role_id: Snowflake | None = None
    role_ban_ticket_id: Snowflake | None = None


_REQUIRED_PANEL_FIELDS = ("title", "panel_message", "channel_id", "ticket_category_id", "transcript_channel_id", "staff_roles")


def _validate_panel_fields(ctx: GuildCtx, data: dict, existing: dict | None) -> dict:
    """Valide les champs reçus (mêmes règles que views/ticket/panel_setup_view)."""
    from views.ticket.panel_setup_view import _parse_panel_emoji, _parse_panel_image_url
    from utils.bienvenue_render import is_discord_message_link

    out = dict(data)

    for key in _REQUIRED_PANEL_FIELDS:
        if key in out and out[key] is None:
            raise _fail(422, f"{key} ne peut pas être null.")

    if "channel_id" in out:
        out["channel_id"] = _text_channel(ctx, out["channel_id"], label="Salon du panel").id
    if "transcript_channel_id" in out:
        out["transcript_channel_id"] = _text_channel(ctx, out["transcript_channel_id"], label="Salon transcript").id
    if "ticket_category_id" in out:
        out["ticket_category_id"] = _category(ctx, out["ticket_category_id"], label="Catégorie des tickets").id
    for key, label in (("closed_category_id", "Catégorie des tickets fermés"), ("backup_category_id", "Catégorie de secours")):
        if key in out and out[key] is not None:
            out[key] = _category(ctx, out[key], label=label).id

    if "staff_roles" in out:
        roles = list(dict.fromkeys(out["staff_roles"]))
        out["staff_roles"] = [_role(ctx, rid, label="Rôle staff").id for rid in roles]
    for key, label in (("ping_role_id", "Rôle ping"), ("role_ban_ticket_id", "Rôle ban ticket")):
        if key in out and out[key] is not None:
            out[key] = _role(ctx, out[key], label=label).id

    if "panel_emoji" in out:
        value = (out["panel_emoji"] or "").strip()
        if value:
            parsed = _parse_panel_emoji(value, ctx.bot)
            if parsed is None:
                raise _fail(422, "Emoji invalide (un seul emoji, ou un emoji personnalisé accessible au bot).")
            value = parsed
        out["panel_emoji"] = value or None

    if "panel_image_url" in out:
        value = (out["panel_image_url"] or "").strip()
        if value:
            parsed = _parse_panel_image_url(value)
            if parsed is None and is_discord_message_link(value):
                raise _fail(422, _MSG_LINK_ERR)
            if parsed is None:
                raise _fail(422, "URL d'image invalide (https:// uniquement, sans espace).")
            if parsed != (existing or {}).get("panel_image_url"):
                _require_gold(ctx, "L'image du panel")
            value = parsed
        out["panel_image_url"] = value or None

    return out


async def _post_or_edit_panel(ctx: GuildCtx, panel_id: str, merged: dict) -> discord.Message:
    from views.ticket.panel_public_view import PanelPublicView

    channel = ctx.guild.get_channel(merged["channel_id"])
    view = PanelPublicView(
        panel_id=panel_id,
        guild_id=ctx.gid,
        title=merged["title"],
        message=merged["panel_message"],
        emoji=merged.get("panel_emoji"),
        image_url=merged.get("panel_image_url") if is_gold(ctx.gid) else None,
    )
    try:
        msg = None
        if merged.get("message_id"):
            try:
                msg = await channel.fetch_message(merged["message_id"])
                await msg.edit(view=view)
            except discord.HTTPException:
                msg = None
        if msg is None:
            msg = await channel.send(view=view)
    except discord.HTTPException as exc:
        raise _fail(502, f"Erreur Discord : {exc}")
    try:
        ctx.bot.add_view(view, message_id=msg.id)
    except Exception:
        log.debug("[DASHBOARD] add_view panel %s ignoré", panel_id, exc_info=True)
    return msg


@router.get("/guilds/{guild_id}/tickets/panels")
@_on_bot_loop
async def tickets_list(ctx: GuildCtx = Depends(guild_access("ticket_panel_list"))):
    return {"panels": await tm.list_panels(ctx.gid), "is_gold": is_gold(ctx.gid)}


@router.post("/guilds/{guild_id}/tickets/panels", status_code=201)
@_on_bot_loop
async def tickets_create(payload: TicketPanelCreate, ctx: GuildCtx = Depends(guild_access("ticket_panel_create"))):
    data = _validate_panel_fields(ctx, payload.model_dump(), existing=None)

    panel_id = f"panel_{int(time.time())}"
    while await tm.get_panel(ctx.gid, panel_id):
        panel_id += "x"

    msg = await _post_or_edit_panel(ctx, panel_id, data)
    try:
        panel = await tm.create_panel(
            guild_id=ctx.gid,
            panel_id=panel_id,
            message_id=msg.id,
            staff_role_ids=data.pop("staff_roles"),
            **data,
        )
    except Exception:
        log.exception("[DASHBOARD] Création panel échouée guild=%s", ctx.gid)
        await _best_effort_delete_message(ctx.guild, data["channel_id"], msg.id)
        raise _fail(500, "La sauvegarde du panel a échoué : le message a été retiré.")
    return {"panel": panel}


@router.patch("/guilds/{guild_id}/tickets/panels/{panel_id}")
@_on_bot_loop
async def tickets_update(panel_id: str, payload: TicketPanelUpdate, ctx: GuildCtx = Depends(guild_access("ticket_panel_edit"))):
    existing = await tm.get_panel(ctx.gid, panel_id)
    if existing is None:
        raise _fail(404, "Panel introuvable sur ce serveur.")

    changes = _validate_panel_fields(ctx, _changes(payload), existing=existing)
    merged = {**existing, **changes}

    old_channel, old_message = existing["channel_id"], existing.get("message_id")
    if merged["channel_id"] != old_channel:
        merged["message_id"] = None  # nouveau salon → nouveau message
    msg = await _post_or_edit_panel(ctx, panel_id, merged)
    if merged["channel_id"] != old_channel:
        await _best_effort_delete_message(ctx.guild, old_channel, old_message)

    panel = await tm.update_panel(
        ctx.gid,
        panel_id,
        staff_role_ids=merged["staff_roles"],
        channel_id=merged["channel_id"],
        message_id=msg.id,
        title=merged["title"],
        panel_message=merged["panel_message"],
        ticket_category_id=merged["ticket_category_id"],
        transcript_channel_id=merged["transcript_channel_id"],
        closed_category_id=merged.get("closed_category_id"),
        backup_category_id=merged.get("backup_category_id"),
        panel_emoji=merged.get("panel_emoji"),
        panel_image_url=merged.get("panel_image_url"),
        ping_role_id=merged.get("ping_role_id"),
        role_ban_ticket_id=merged.get("role_ban_ticket_id"),
    )
    return {"panel": panel}


@router.delete("/guilds/{guild_id}/tickets/panels/{panel_id}")
@_on_bot_loop
async def tickets_delete(panel_id: str, ctx: GuildCtx = Depends(guild_access("ticket_panel_delete"))):
    panel = await tm.get_panel(ctx.gid, panel_id)
    if panel is None:
        raise _fail(404, "Panel introuvable sur ce serveur.")
    await _best_effort_delete_message(ctx.guild, panel.get("channel_id"), panel.get("message_id"))
    await tm.delete_panel(ctx.gid, panel_id)
    return {"deleted": panel_id}


# ============================================================
# 🎭 RÔLE RÉACTION
# ============================================================

class ReactionCouple(_Body):
    emoji: str = Field(min_length=1, max_length=100)
    role_id: Snowflake


class ReactionRoleCreate(_Body):
    channel_id: Snowflake
    text: str | None = Field(default=None, max_length=1000)
    reactions: list[ReactionCouple] = Field(min_length=1)


def _validate_reaction_emoji(ctx: GuildCtx, raw: str) -> str:
    from views.reaction_role.config_view import _is_single_unicode_emoji

    raw = raw.strip()
    if raw.startswith("<"):
        partial = discord.PartialEmoji.from_str(raw)
        if partial.id is None:
            raise _fail(422, f"Emoji personnalisé invalide : {raw}")
        if ctx.bot.get_emoji(partial.id) is None:
            raise _fail(422, f"Le bot n'a pas accès à l'emoji personnalisé {raw}.")
        return raw
    if not _is_single_unicode_emoji(raw):
        raise _fail(422, f"« {raw} » n'est pas un emoji unique valide.")
    return raw


@router.get("/guilds/{guild_id}/role-reaction")
@_on_bot_loop
async def role_reaction_list(ctx: GuildCtx = Depends(guild_access("config_role_reaction"))):
    messages = await rr.obtenir_tous_messages(ctx.gid)
    return {
        "messages": sorted(messages.values(), key=lambda m: m.get("created_at") or ""),
        "limits": {
            "max_messages": rr.obtenir_limite_messages(ctx.gid),
            "max_couples_per_message": rr.obtenir_limite_couples(ctx.gid),
        },
        "is_gold": is_gold(ctx.gid),
    }


@router.post("/guilds/{guild_id}/role-reaction", status_code=201)
@_on_bot_loop
async def role_reaction_create(payload: ReactionRoleCreate, ctx: GuildCtx = Depends(guild_access("config_role_reaction"))):
    from views.reaction_role.config_view import DEFAULT_TEXT, build_sent_message_view

    ok, reason = await rr.peut_creer_message(ctx.gid)
    if not ok:
        raise _fail(403, reason)

    max_couples = rr.obtenir_limite_couples(ctx.gid)
    if len(payload.reactions) > max_couples:
        raise _fail(403, f"Limite atteinte : {max_couples} couples emoji/rôle par message maximum.")

    couples: list[dict] = []
    seen: set[str] = set()
    for item in payload.reactions:
        emoji = _validate_reaction_emoji(ctx, item.emoji)
        if emoji in seen:
            raise _fail(422, f"L'emoji {emoji} est utilisé plusieurs fois.")
        seen.add(emoji)
        role = _role(ctx, item.role_id, label=f"Rôle de {emoji}", assignable=True)
        couples.append({"emoji": emoji, "role_id": role.id})

    channel = _text_channel(
        ctx, payload.channel_id, label="Salon",
        perms=("view_channel", "send_messages", "read_message_history", "add_reactions", "manage_roles"),
    )
    text = (payload.text or "").strip() or DEFAULT_TEXT

    try:
        msg = await channel.send(view=build_sent_message_view(text, ctx.guild, couples))
    except discord.HTTPException as exc:
        raise _fail(502, f"Envoi impossible : {exc}")

    for couple in couples:
        try:
            await msg.add_reaction(couple["emoji"])
        except discord.HTTPException:
            log.warning("[DASHBOARD] Réaction impossible %s sur msg %s", couple["emoji"], msg.id)

    await rr.creer_message_reaction(ctx.gid, channel.id, msg.id, text, couples)
    return {"message": await rr.obtenir_message_reaction(ctx.gid, msg.id)}


@router.delete("/guilds/{guild_id}/role-reaction/{message_id}")
@_on_bot_loop
async def role_reaction_delete(message_id: int, ctx: GuildCtx = Depends(guild_access("config_role_reaction"))):
    data = await rr.obtenir_message_reaction(ctx.gid, message_id)
    if data is None:
        raise _fail(404, "Message rôle-réaction introuvable sur ce serveur.")
    await rr.supprimer_message_reaction(ctx.gid, message_id)
    await _best_effort_delete_message(ctx.guild, data.get("channel_id"), message_id)
    return {"deleted": message_id}


# ============================================================
# 🎉 GIVEAWAY
# ============================================================

class GiveawayRequirements(_Body):
    role_id: Snowflake | None = None
    forbidden_role_id: Snowflake | None = None
    min_invites: int | None = Field(default=None, ge=0, le=10_000)
    min_server_age_days: int | None = Field(default=None, ge=0, le=3650)
    min_account_age_days: int | None = Field(default=None, ge=0, le=3650)  # [AJOUT SITE] âge du compte Discord


class GiveawayBonusEntry(_Body):  # [AJOUT SITE] participations bonus (comme /giveaway create)
    role_id: Snowflake
    extra: int = Field(ge=1, le=gw.MAX_BONUS_EXTRA)


class GiveawayCreate(_Body):
    prize: str = Field(min_length=1, max_length=500)
    duration_seconds: int = Field(ge=1, le=365 * 86400)
    winners_count: int = Field(default=1, ge=1, le=100)  # plafond réel : gw.max_winners (15 / 25 Gold+) → 422 lisible
    channel_id: Snowflake
    requirements: GiveawayRequirements = Field(default_factory=GiveawayRequirements)
    bonus_entries: list[GiveawayBonusEntry] = Field(default_factory=list, max_length=gw.MAX_BONUS_ROLES)  # [AJOUT SITE]


class GiveawayUpdate(_Body):  # [AJOUT SITE] giveaway en cours : prix et nombre de gagnants
    prize: str | None = Field(default=None, min_length=1, max_length=500)
    winners_count: int | None = Field(default=None, ge=1, le=100)


class GiveawayDuration(_Body):  # [AJOUT SITE] > 0 : prolonger, < 0 : réduire
    delta_seconds: int = Field(ge=-365 * 86400, le=365 * 86400)


class GiveawayReroll(_Body):  # [AJOUT SITE] null = remplacer tous les gagnants
    replace: list[Snowflake] | None = Field(default=None, max_length=100)


class BlacklistAdd(_Body):
    user_id: Snowflake
    reason: str | None = Field(default=None, max_length=200)
    expires_at: datetime | None = None


async def _owned_giveaway(ctx: GuildCtx, giveaway_id: str) -> dict:
    giveaway = await gw.get_giveaway(giveaway_id)
    if giveaway is None or giveaway.get("guild_id") != ctx.gid:
        raise _fail(404, "Giveaway introuvable sur ce serveur.")
    return giveaway


def _clean_message(text: str) -> str:
    return text.replace("**", "").replace("-# ", "")


@router.get("/guilds/{guild_id}/giveaways")
@_on_bot_loop
async def giveaways_list(ctx: GuildCtx = Depends(guild_access("giveaway_list"))):
    active = await gw.get_active_giveaways(ctx.gid)
    for g in active:
        g["participants_count"] = await gw.count_participants(g["id"])
    return {
        "active": active,
        "ended": await gw.get_ended_giveaways(ctx.gid, limit=10),
        # [AJOUT SITE] limites à afficher dans le formulaire
        "limits": {
            "max_winners": gw.max_winners(ctx.gid),
            "max_winners_gold": gw.MAX_WINNERS_GOLD,
            "max_bonus_roles": gw.MAX_BONUS_ROLES,
            "max_bonus_extra": gw.MAX_BONUS_EXTRA,
        },
        "is_gold": is_gold(ctx.gid),
    }


@router.post("/guilds/{guild_id}/giveaways", status_code=201)
@_on_bot_loop
async def giveaways_create(payload: GiveawayCreate, ctx: GuildCtx = Depends(guild_access("giveaway_create"))):
    from views.giveaway.panel_view import build_giveaway_panel

    channel = _text_channel(ctx, payload.channel_id, label="Salon du giveaway")

    requirements = {k: v for k, v in payload.requirements.model_dump().items() if v}
    for key, label in (("role_id", "Rôle requis"), ("forbidden_role_id", "Rôle interdit")):
        if key in requirements:
            _role(ctx, requirements[key], label=label)
    if requirements.get("role_id") and requirements.get("role_id") == requirements.get("forbidden_role_id"):
        raise _fail(422, "Le rôle requis et le rôle interdit ne peuvent pas être identiques.")

    bonus_entries = []
    for entry in payload.bonus_entries:  # [AJOUT SITE]
        role = _role(ctx, entry.role_id, label="Rôle bonus")
        if any(b["role_id"] == role.id for b in bonus_entries):
            raise _fail(422, f"Le rôle bonus @{role.name} est indiqué plusieurs fois.")
        bonus_entries.append({"role_id": role.id, "extra": entry.extra})

    try:
        giveaway_id = await gw.create_giveaway(
            guild_id=ctx.gid,
            channel_id=channel.id,
            host_id=ctx.user_id,
            prize=payload.prize,
            winners_count=payload.winners_count,
            duration_seconds=payload.duration_seconds,
            requirements=requirements,
            bonus_entries=bonus_entries,
        )
    except ValueError as exc:
        raise _fail(422, str(exc))

    # [AJOUT SITE] Le panneau est construit à partir du giveaway enregistré
    # (même données que sur Discord : bonus, mode bouton, conditions…).
    panel_data = await gw.get_giveaway(giveaway_id)
    panel_data["participants_count"] = 0
    try:
        # 2026-12-01 : participation par bouton (le panneau le contient) —
        # plus de réaction 🎉 ; aucune notification depuis le panneau.
        msg = await channel.send(
            view=build_giveaway_panel(panel_data, ctx.guild),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException as exc:
        await gw.delete_giveaway(giveaway_id)  # rollback, comme sur Discord
        raise _fail(502, f"Erreur Discord : {exc}")

    await gw.set_message_id(giveaway_id, msg.id)
    return {"giveaway": await gw.get_giveaway(giveaway_id)}


@router.patch("/guilds/{guild_id}/giveaways/{giveaway_id}")
@_on_bot_loop
async def giveaways_update(giveaway_id: str, payload: GiveawayUpdate, ctx: GuildCtx = Depends(guild_access("giveaway_manage"))):
    """[AJOUT SITE] Comme « Changer le prix » / « Nombre de gagnants » de /giveaway manage."""
    from utils.giveaway_logic import log_action, refresh_panel_now

    giveaway = await _owned_giveaway(ctx, giveaway_id)
    if giveaway["ended"]:
        raise _fail(409, "Ce giveaway est déjà terminé.")
    data = _changes(payload)
    for key in ("prize", "winners_count"):
        if key in data and data[key] is None:
            raise _fail(422, f"{key} ne peut pas être null.")
    if data.get("winners_count", 1) > gw.max_winners(ctx.gid):
        raise _fail(422, _clean_message(gw.winners_limit_message(ctx.gid)))

    try:
        updated = await gw.update_giveaway(giveaway_id, **data)
    except ValueError as exc:
        raise _fail(422, str(exc))
    if updated is None:
        raise _fail(404, "Giveaway introuvable sur ce serveur.")

    await refresh_panel_now(ctx.guild, giveaway_id)
    if "prize" in data and data["prize"] != giveaway["prize"]:
        await log_action(ctx.gid, ctx.user_id, "Prix du giveaway modifié (site)", updated, f"Avant : {giveaway['prize'][:400]}")
    if "winners_count" in data and data["winners_count"] != giveaway["winners_count"]:
        await log_action(ctx.gid, ctx.user_id, "Nombre de gagnants modifié (site)", updated,
                         f"{giveaway['winners_count']} → {data['winners_count']}")
    return {"giveaway": updated}


@router.post("/guilds/{guild_id}/giveaways/{giveaway_id}/duration")
@_on_bot_loop
async def giveaways_adjust_duration(giveaway_id: str, payload: GiveawayDuration, ctx: GuildCtx = Depends(guild_access("giveaway_manage"))):
    """[AJOUT SITE] Prolonger (> 0) ou réduire (< 0), mêmes bornes que sur Discord
    (il doit rester au moins 10 s ; fin au plus 1 an après la création)."""
    from utils.giveaway_logic import adjust_end_time, log_action, refresh_panel_now

    await _owned_giveaway(ctx, giveaway_id)
    if payload.delta_seconds == 0:
        raise _fail(422, "La durée à ajouter ou retirer ne peut pas être nulle.")

    updated, error = await adjust_end_time(giveaway_id, payload.delta_seconds)
    if error:
        raise _fail(422, _clean_message(re.sub(r"<t:(\d+):\w>", lambda m: datetime.fromtimestamp(int(m.group(1)), timezone.utc).strftime("%d/%m/%Y %H:%M UTC"), error)))

    await refresh_panel_now(ctx.guild, giveaway_id)
    action = "Giveaway prolongé (site)" if payload.delta_seconds > 0 else "Giveaway réduit (site)"
    await log_action(ctx.gid, ctx.user_id, action, updated, f"{payload.delta_seconds:+d} s")
    return {"giveaway": updated}


@router.post("/guilds/{guild_id}/giveaways/{giveaway_id}/end")
@_on_bot_loop
async def giveaways_end(giveaway_id: str, ctx: GuildCtx = Depends(guild_access("giveaway_manage"))):
    # [AJOUT SITE] close_giveaway directement (claim_end atomique + log « terminé manuellement »).
    from utils.giveaway_logic import close_giveaway

    giveaway = await _owned_giveaway(ctx, giveaway_id)
    if giveaway["ended"]:
        raise _fail(409, "Ce giveaway est déjà terminé.")

    winners = await close_giveaway(ctx.bot, giveaway_id, actor_id=ctx.user_id)
    if winners is None:
        raise _fail(409, "Ce giveaway est déjà terminé ou en cours de clôture.")
    return {"giveaway": await gw.get_giveaway(giveaway_id), "winners": winners}


@router.post("/guilds/{guild_id}/giveaways/{giveaway_id}/reroll")
@_on_bot_loop
async def giveaways_reroll(giveaway_id: str, payload: GiveawayReroll, ctx: GuildCtx = Depends(guild_access("giveaway_manage"))):
    """[AJOUT SITE] Reroll partiel (comme /giveaway manage) : nouveaux gagnants tirés
    parmi les participants éligibles, en excluant tous les anciens gagnants."""
    from utils.giveaway_logic import reroll

    giveaway = await _owned_giveaway(ctx, giveaway_id)
    if not giveaway["ended"]:
        raise _fail(409, "Le giveaway n'est pas encore terminé.")

    result = await reroll(ctx.bot, giveaway_id, replace=payload.replace, actor_id=ctx.user_id)
    if isinstance(result, str):
        raise _fail(422, _clean_message(result))
    new, replaced = result
    return {"giveaway": await gw.get_giveaway(giveaway_id), "new": new, "replaced": replaced}


@router.get("/guilds/{guild_id}/giveaways/{giveaway_id}/participants")
@_on_bot_loop
async def giveaways_participants(giveaway_id: str, ctx: GuildCtx = Depends(guild_access("giveaway_manage"))):
    """[AJOUT SITE] Liste des participants : Gold+, comme sur Discord."""
    _require_gold(ctx, "La liste des participants")
    await _owned_giveaway(ctx, giveaway_id)
    participants = await gw.get_participants(giveaway_id)
    return {"participants": participants, "count": len(participants)}


@router.delete("/guilds/{guild_id}/giveaways/{giveaway_id}")
@_on_bot_loop
async def giveaways_delete(giveaway_id: str, ctx: GuildCtx = Depends(guild_access("giveaway_manage"))):
    from utils.giveaway_logic import log_action

    giveaway = await _owned_giveaway(ctx, giveaway_id)
    await _best_effort_delete_message(ctx.guild, giveaway.get("channel_id"), giveaway.get("message_id"))
    await gw.delete_giveaway(giveaway_id)
    await log_action(ctx.gid, ctx.user_id, "Giveaway supprimé (site)", giveaway)  # [AJOUT SITE]
    return {"deleted": giveaway_id}


@router.get("/guilds/{guild_id}/giveaways/blacklist")
@_on_bot_loop
async def giveaways_blacklist_get(ctx: GuildCtx = Depends(guild_access("giveaway_blacklist"))):
    return {"blacklist": await gw.get_blacklist(ctx.gid)}


@router.post("/guilds/{guild_id}/giveaways/blacklist", status_code=201)
@_on_bot_loop
async def giveaways_blacklist_add(payload: BlacklistAdd, ctx: GuildCtx = Depends(guild_access("giveaway_blacklist"))):
    expires = payload.expires_at
    if expires is not None:
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            raise _fail(422, "La date d'expiration doit être dans le futur.")
    entry = await gw.add_to_blacklist(ctx.gid, payload.user_id, ctx.user_id, payload.reason, expires)
    return {"entry": entry}


@router.delete("/guilds/{guild_id}/giveaways/blacklist/{user_id}")
@_on_bot_loop
async def giveaways_blacklist_remove(user_id: int, ctx: GuildCtx = Depends(guild_access("giveaway_blacklist"))):
    if not await gw.remove_from_blacklist(ctx.gid, user_id):
        raise _fail(404, "Cet utilisateur n'est pas blacklisté.")
    return {"removed": user_id}


# ============================================================
# 🔊 JOIN TO CREATE
# ============================================================

class TriggerCreate(_Body):
    category_id: Snowflake
    name: str = Field(min_length=1, max_length=100)


class TriggerRename(_Body):
    name: str = Field(min_length=1, max_length=100)


async def _owned_trigger(ctx: GuildCtx, trigger_id: int) -> dict:
    trigger = await jtc.get_trigger(trigger_id)
    if trigger is None or trigger.get("guild_id") != ctx.gid:
        raise _fail(404, "Salon déclencheur introuvable sur ce serveur.")
    return trigger


@router.get("/guilds/{guild_id}/join-to-create")
@_on_bot_loop
async def jtc_list(ctx: GuildCtx = Depends(guild_access("config_join_to_create"))):
    return {
        "triggers": await jtc.list_triggers(ctx.gid),
        "limit": jtc.get_trigger_limit(ctx.gid),
        "is_gold": is_gold(ctx.gid),
    }


@router.post("/guilds/{guild_id}/join-to-create", status_code=201)
@_on_bot_loop
async def jtc_create(payload: TriggerCreate, ctx: GuildCtx = Depends(guild_access("config_join_to_create"))):
    can_add, count, limit = await jtc.can_add_trigger(ctx.gid)
    if not can_add:
        raise _fail(403, f"Limite de salons déclencheurs atteinte ({count}/{limit}).")
    if await jtc.category_already_used(ctx.gid, payload.category_id):
        raise _fail(409, "Cette catégorie est déjà utilisée par un autre salon déclencheur.")

    category = _category(ctx, payload.category_id)
    try:
        channel = await ctx.guild.create_voice_channel(
            name=payload.name, category=category, reason=f"Join to Create — nouveau déclencheur (site) par {ctx.member}",
        )
    except discord.Forbidden:
        raise _fail(403, "Permissions insuffisantes pour créer ce salon.")
    except discord.HTTPException:
        raise _fail(502, "Erreur Discord lors de la création du salon.")

    try:
        trigger = await jtc.create_trigger(
            ctx.gid, trigger_channel_id=channel.id, trigger_channel_name=payload.name, category_id=category.id,
        )
    except Exception:
        log.exception("[DASHBOARD] Enregistrement déclencheur échoué guild=%s", ctx.gid)
        try:
            await channel.delete(reason="Join to Create — enregistrement échoué")
        except (discord.Forbidden, discord.HTTPException):
            pass
        raise _fail(500, "Erreur interne : le salon n'a pas été créé.")
    return {"trigger": trigger}


@router.patch("/guilds/{guild_id}/join-to-create/{trigger_id}")
@_on_bot_loop
async def jtc_rename(trigger_id: int, payload: TriggerRename, ctx: GuildCtx = Depends(guild_access("config_join_to_create"))):
    trigger = await _owned_trigger(ctx, trigger_id)
    channel = ctx.guild.get_channel(trigger.get("trigger_channel_id"))
    if isinstance(channel, discord.VoiceChannel) and channel.name != payload.name:
        try:
            await channel.edit(name=payload.name, reason=f"Join to Create — renommage (site) par {ctx.member}")
        except discord.Forbidden:
            raise _fail(403, "Permissions insuffisantes pour renommer ce salon.")
        except discord.HTTPException:
            raise _fail(502, "Erreur Discord lors du renommage.")
    return {"trigger": await jtc.rename_trigger(trigger_id, payload.name)}


@router.delete("/guilds/{guild_id}/join-to-create/{trigger_id}")
@_on_bot_loop
async def jtc_delete(trigger_id: int, ctx: GuildCtx = Depends(guild_access("config_join_to_create"))):
    trigger = await _owned_trigger(ctx, trigger_id)
    channel = ctx.guild.get_channel(trigger.get("trigger_channel_id"))
    if isinstance(channel, discord.VoiceChannel):
        try:
            await channel.delete(reason=f"Join to Create — suppression déclencheur (site) par {ctx.member}")
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.warning("[DASHBOARD] Suppression salon déclencheur échouée guild=%s : %s", ctx.gid, exc)
    await jtc.delete_trigger(trigger_id)
    return {"deleted": trigger_id}


# ============================================================
# 📡 MEDIA LINK
# ============================================================

class MediaConnectionCreate(_Body):
    platform: Literal["youtube", "twitch"]
    external_id: str = Field(min_length=1, max_length=128)


class MediaRuleCreate(_Body):
    connection_id: int
    event_type: str = Field(min_length=1, max_length=48)
    channel_id: Snowflake
    template_id: int | None = None
    mention_role_id: Snowflake | None = None


class MediaRuleUpdate(_Body):
    enabled: bool


def _event_catalog() -> dict[str, list[dict]]:
    """Types d'événements par plateforme (même catalogue que la vue Discord)."""
    from views.medialink.medialink_events_view import _PLATFORM_EVENT_CATALOGS

    return {
        platform: [{"event_type": et, "label": label} for _cap, et, label, _emoji in catalog]
        for platform, catalog in _PLATFORM_EVENT_CATALOGS.items()
    }


async def _owned_connection(ctx: GuildCtx, connection_id: int) -> dict:
    for connection in await ml.list_connections(ctx.gid):
        if connection["id"] == connection_id:
            return connection
    raise _fail(404, "Connexion introuvable sur ce serveur.")


async def _owned_rule(ctx: GuildCtx, rule_id: int) -> dict:
    for connection in await ml.list_connections(ctx.gid):
        for rule in await ml.list_rules(connection["id"]):
            if rule["id"] == rule_id:
                return rule
    raise _fail(404, "Règle introuvable sur ce serveur.")


@router.get("/guilds/{guild_id}/medialink")
@_on_bot_loop
async def medialink_get(ctx: GuildCtx = Depends(guild_access("medialink_config"))):
    connections = []
    for connection in await ml.list_connections(ctx.gid):
        connections.append({**connection, "rules": await ml.list_rules(connection["id"])})
    return {
        "connections": connections,
        "templates": await ml.list_templates(ctx.gid),
        "platforms": [p for p in ml.KNOWN_PLATFORMS if p not in ml.BLOCKED_PLATFORMS],
        "event_catalog": _event_catalog(),
    }


@router.post("/guilds/{guild_id}/medialink/connections", status_code=201)
@_on_bot_loop
async def medialink_connection_add(payload: MediaConnectionCreate, ctx: GuildCtx = Depends(guild_access("medialink_config"))):
    from utils.medialink import event_manager
    from utils.medialink.providers import twitch as twitch_mod
    from utils.medialink.providers import youtube as youtube_mod

    if payload.platform in ml.BLOCKED_PLATFORMS:
        raise _fail(422, "Cette plateforme n'est pas disponible.")

    provider_cls, not_found_exc, auth_exc = {
        "youtube": (youtube_mod.YouTubeProvider, youtube_mod.ProviderNotFoundError, youtube_mod.ProviderAuthError),
        "twitch": (twitch_mod.TwitchProvider, twitch_mod.ProviderNotFoundError, twitch_mod.ProviderAuthError),
    }[payload.platform]

    provider = provider_cls()
    try:
        account = await provider.get_account(payload.external_id)
    except not_found_exc:
        raise _fail(404, "Aucun compte trouvé pour cet identifiant.")
    except auth_exc:
        log.error("[DASHBOARD] Auth provider %s refusée (clé API invalide/quota) guild=%s", payload.platform, ctx.gid)
        raise _fail(502, "Impossible de vérifier le compte pour le moment, réessayez plus tard.")
    except httpx.HTTPError:
        log.exception("[DASHBOARD] Erreur réseau provider %s guild=%s", payload.platform, ctx.gid)
        raise _fail(502, "Impossible de contacter la plateforme, réessayez plus tard.")
    finally:
        await provider.disconnect()

    try:
        connection = await ml.add_connection(
            ctx.gid,
            payload.platform,
            account.external_id,
            external_username=account.username,
            external_url=account.url,
            avatar_url=account.avatar_url,
        )
    except IntegrityError:
        raise _fail(409, f"{account.username or payload.external_id} est déjà connecté sur ce serveur.")

    # Anti-rétroactif : on ignore les contenus déjà publiés (comme sur Discord).
    try:
        await provider.connect(account.external_id)
        baseline = await provider.fetch_events()
        await event_manager.seed_baseline_events(connection["id"], baseline)
    except Exception:
        log.warning("[DASHBOARD] Baseline anti-rétroactif échouée guild=%s connection=%s", ctx.gid, connection["id"], exc_info=True)
    finally:
        await provider.disconnect()

    return {"connection": connection}


@router.delete("/guilds/{guild_id}/medialink/connections/{connection_id}")
@_on_bot_loop
async def medialink_connection_delete(connection_id: int, ctx: GuildCtx = Depends(guild_access("medialink_config"))):
    await _owned_connection(ctx, connection_id)
    await ml.remove_connection(ctx.gid, connection_id)
    return {"deleted": connection_id}


@router.post("/guilds/{guild_id}/medialink/rules", status_code=201)
@_on_bot_loop
async def medialink_rule_add(payload: MediaRuleCreate, ctx: GuildCtx = Depends(guild_access("medialink_config"))):
    connection = await _owned_connection(ctx, payload.connection_id)

    allowed = {e["event_type"] for e in _event_catalog().get(connection["platform"], [])}
    if payload.event_type not in allowed:
        raise _fail(422, f"Type d'événement invalide pour {connection['platform']} : {', '.join(sorted(allowed))}.")

    channel = _text_channel(ctx, payload.channel_id, label="Salon d'annonce")

    if payload.template_id is not None:
        if not any(t["id"] == payload.template_id for t in await ml.list_templates(ctx.gid)):
            raise _fail(422, "Template introuvable sur ce serveur.")
    mention_role_id = _opt_role(ctx, payload.mention_role_id, "Rôle à mentionner")

    rule = await ml.add_rule(
        connection["id"], payload.event_type, channel.id,
        template_id=payload.template_id, mention_role_id=mention_role_id,
    )
    return {"rule": rule}


@router.patch("/guilds/{guild_id}/medialink/rules/{rule_id}")
@_on_bot_loop
async def medialink_rule_toggle(rule_id: int, payload: MediaRuleUpdate, ctx: GuildCtx = Depends(guild_access("medialink_config"))):
    await _owned_rule(ctx, rule_id)
    await ml.set_rule_enabled(rule_id, payload.enabled)
    return {"rule_id": rule_id, "enabled": payload.enabled}


@router.delete("/guilds/{guild_id}/medialink/rules/{rule_id}")
@_on_bot_loop
async def medialink_rule_delete(rule_id: int, ctx: GuildCtx = Depends(guild_access("medialink_config"))):
    await _owned_rule(ctx, rule_id)
    await ml.remove_rule(rule_id)
    return {"deleted": rule_id}


# ============================================================
# 🔌 Enregistrement
# ============================================================


# ============================================================
# 🔎 LOOKUP — noms et images Discord à partir d'IDs  [AJOUT SITE]
# Utilisé par /admin/boutique et la page Équipe du site.
# Hors du préfixe /dashboard : route POST /lookup, jeton Bearer seul
# (pas de X-Discord-User-Id, le site l'appelle pour ses pages admin).
# Ne renvoie que des infos publiques : nom, pseudo, avatar d'un membre ;
# nom et icône d'un serveur où le bot est présent. Le site met 6 h en cache.
# ============================================================

_LOOKUP_MAX_IDS = 100               # IDs par requête
_LOOKUP_MAX_FETCH_PER_REQUEST = 25  # appels fetch_user (API Discord) par requête
_LOOKUP_MAX_FETCH_PER_MINUTE = 300  # appels fetch_user pour tout le bot
_lookup_fetch_times: deque[float] = deque()


class LookupBody(_Body):
    ids: list[Snowflake] = Field(min_length=1, max_length=_LOOKUP_MAX_IDS)


def _lookup_may_fetch() -> bool:
    """Quota global sur une minute glissante : protège le bot du rate limit Discord."""
    now = time.monotonic()
    while _lookup_fetch_times and now - _lookup_fetch_times[0] > 60:
        _lookup_fetch_times.popleft()
    if len(_lookup_fetch_times) >= _LOOKUP_MAX_FETCH_PER_MINUTE:
        return False
    _lookup_fetch_times.append(now)
    return True


async def _lookup_resolve(bot: Any, ids: list[int]) -> dict[str, dict]:
    results: dict[str, dict] = {}
    fetched = 0

    for snowflake in ids:
        key = str(snowflake)

        guild = bot.get_guild(snowflake)
        if guild is not None:
            results[key] = {
                "type": "guild",
                "name": guild.name,
                "username": None,
                "image_url": guild.icon.with_size(128).url if guild.icon else None,
            }
            continue

        user = bot.get_user(snowflake)
        if user is None and fetched < _LOOKUP_MAX_FETCH_PER_REQUEST and _lookup_may_fetch():
            fetched += 1
            try:
                user = await bot.fetch_user(snowflake)
            except discord.NotFound:
                user = None
            except discord.HTTPException as exc:
                log.warning("[LOOKUP] fetch_user %s impossible : %s", snowflake, exc.status)
                user = None

        if user is not None:
            results[key] = {
                "type": "user",
                "name": user.global_name or user.name,
                "username": user.name,
                "image_url": user.display_avatar.with_size(128).url,
            }

    return results


@app.post("/lookup", dependencies=[Depends(require_token)], response_class=_SafeJSONResponse)
@limiter.limit("30/minute")
async def lookup(request: Request, payload: LookupBody):
    ids = list(dict.fromkeys(payload.ids))  # sans doublons, ordre conservé
    return {"results": await _run(_lookup_resolve(_bot(), ids), timeout=20.0)}

app.include_router(router)
