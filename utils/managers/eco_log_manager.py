"""
utils/managers/eco_log_manager.py — Logs du système d'économie + départs.

Envoie un EMBED (cf. utils/log_embed.py : couleur selon l'évènement, pied
de page « GuideOn Studio ») dans le salon choisi dans /eco config
(EcoConfig.log_channel_id). Aucun salon configuré = aucun log.

Mise en forme (Paul, 2026-12) : chaque ligne commence par un emoji entre
`…`, comme la fiche article de /eco shop (« `👤` **Membre** : … »). Les
emojis sont posés automatiquement par `with_line_emojis` selon le nom du
champ (FIELD_EMOJIS) : un nouveau log n'a rien à faire de plus. La raison
est affichée entre `…`.

Toujours envoyé avec AllowedMentions.none() : les mentions s'affichent
mais ne notifient personne. Un échec d'envoi (salon supprimé, permission
retirée) est seulement journalisé en console : il ne doit jamais faire
échouer l'action économique qui a déjà été enregistrée. Sans la permission
« Intégrer des liens », le log part en texte simple.

Prévu pour accueillir les futurs mouvements (dons /eco pay, achats
boutique) : il suffit d'ajouter une fonction log_xxx() qui appelle
send_eco_log().
"""
from __future__ import annotations

import logging
import re
from typing import Optional

import discord

from utils.log_embed import COLOR_ADD, COLOR_CONFIG, COLOR_INFO, COLOR_REMOVE, COLOR_SHOP, COLOR_WARN, send_log_embed
from utils.managers.eco_manager import EcoMutationResult, find_departed, load_eco_config, money, wipe_member

log = logging.getLogger(__name__)

FOOTER = "GuideOn Studio"

# ============================================================
# 😂 Emojis des lignes de log (entre ``, comme /eco shop)
# ============================================================
FIELD_EMOJIS: dict[str, str] = {
    "Membre": "👤",
    "Par": "🛡️",
    "Montant": "💵",
    "Solde": "🏦",
    "Soldes": "🏦",
    "Raison": "📝",
    "De": "📤",
    "À": "📥",
    "Message": "💬",
    "Article": "🛒",
    "Article créé": "🆕",
    "Article supprimé": "🗑️",
    "Prix": "💰",
    "Rôle": "🎭",
    "Fin": "⏳",
    "Remboursé": "↩️",
    "Objet utilisé": "📦",
    "Solde perdu": "💸",
    "Inventaire perdu": "🎒",
    "Éléments retirés": "🗑️",
    "Salon": "📍",
    "Salon des logs": "📍",
    "Récompense": "🎁",
    "Gagnants": "🏆",
}
DEFAULT_LINE_EMOJI = "✏️"  # ligne sans champ connu (modification de config, etc.)
NOTE_EMOJI = "ℹ️"          # petites notes « -# … »

_FIELD_RE = re.compile(r"^\*\*([^*]+?)\*\* :")


def code(text: Optional[str]) -> str:
    """Texte libre (raison…) affiché entre `…` : sur une ligne, sans accent grave."""
    clean = " ".join((text or "").replace("`", "ˋ").split())
    return f"`{clean}`" if clean else ""


def with_line_emojis(lines: list[str], default: str = DEFAULT_LINE_EMOJI) -> list[str]:
    """Ajoute l'emoji `…` devant chaque ligne qui n'en a pas encore.

    « **Champ** : … » → emoji du champ (FIELD_EMOJIS), sinon `default`.
    « -# note » → « -# `ℹ️` note » (sauf « -# … et N autre(s) »).
    Une ligne contenant déjà plusieurs lignes est traitée ligne par ligne.
    """
    out: list[str] = []
    for block in lines:
        for line in str(block).split("\n"):
            if not line.strip() or line.startswith("`"):
                out.append(line)
            elif line.startswith("-# "):
                rest = line[3:]
                out.append(line if rest.startswith(("`", "…")) else f"-# `{NOTE_EMOJI}` {rest}")
            else:
                m = _FIELD_RE.match(line)
                emoji = FIELD_EMOJIS.get(m.group(1).strip(), default) if m else default
                out.append(f"`{emoji}` {line}")
    return out


async def send_eco_log(
    guild: discord.Guild, title: str, lines: list[str], *,
    cfg: Optional[dict] = None, color: discord.Colour = COLOR_INFO,
    default_emoji: str = DEFAULT_LINE_EMOJI,
) -> bool:
    """Envoie un log économie (embed) dans le salon configuré (ne lève jamais). True si envoyé."""
    try:
        cfg = cfg or await load_eco_config(guild.id)
    except Exception:
        log.exception("[ECO_LOG] Lecture de la config impossible (guild=%s)", guild.id)
        return False
    return await send_log_embed(guild, cfg.get("log_channel_id"), title, with_line_emojis(lines, default_emoji),
                                color=color, footer=FOOTER, tag="ECO_LOG", timestamp=False)


async def log_admin_change(
    guild: discord.Guild, result: EcoMutationResult, *, actor_id: int, reason: Optional[str]
) -> None:
    """Ajout ou retrait d'argent par un admin (/eco gestion)."""
    cfg = await load_eco_config(guild.id)
    added = result.amount_applied > 0
    title = (
        "<:plus:1495444111505752154> Ajout d'argent" if added
        else "<:moins:1508532114465882285> Retrait d'argent"
    )
    sign = "+" if added else ""
    lines = [
        f"**Membre** : <@{result.user_id}>",
        f"**Par** : <@{actor_id}>",
        f"**Montant** : {sign}{money(result.amount_applied, cfg)}",
        f"**Solde** : {money(result.old_balance, cfg)} ➜ **{money(result.new_balance, cfg)}**",
    ]
    if reason:
        if code(reason):
            lines.append(f"**Raison** : {code(reason)}")
    await send_eco_log(guild, title, lines, cfg=cfg, color=COLOR_ADD if added else COLOR_REMOVE)


async def log_departure(guild: discord.Guild, user_id: int, lost: int, items_lost: int = 0) -> None:
    """Membre parti du serveur : solde remis à 0, inventaire perdu."""
    cfg = await load_eco_config(guild.id)
    lines = [
        f"**Membre** : <@{user_id}> (`{user_id}`)",
        f"**Solde perdu** : {money(lost, cfg)}",
    ]
    if items_lost:
        lines.append(f"**Inventaire perdu** : {items_lost} article(s)")
    await send_eco_log(guild, "🚪 Départ du serveur", lines, cfg=cfg, color=COLOR_REMOVE)


OFFLINE_LOG_MAX_LINES = 20


async def log_offline_departures(guild: discord.Guild, wiped: list[tuple[int, int]]) -> None:
    """Départs rattrapés au démarrage : UN seul message groupé (pas de spam)."""
    cfg = await load_eco_config(guild.id)
    lines = [f"`👤` <@{uid}> (`{uid}`) : -{money(lost, cfg)}" for uid, lost in wiped[:OFFLINE_LOG_MAX_LINES]]
    if len(wiped) > OFFLINE_LOG_MAX_LINES:
        lines.append(f"-# … et {len(wiped) - OFFLINE_LOG_MAX_LINES} autre(s).")
    lines.append("-# Départs survenus pendant que le bot était hors ligne.")
    await send_eco_log(guild, f"🚪 Départs du serveur ({len(wiped)})", lines, cfg=cfg, color=COLOR_REMOVE)


async def log_config_change(guild: discord.Guild, actor_id: int, change: str) -> None:
    """Modification de la configuration (/eco config)."""
    await send_eco_log(guild, "⚙️ Configuration modifiée", [f"**Par** : <@{actor_id}>", change], color=COLOR_CONFIG,
                       default_emoji="⚙️")


# ============================================================
# 🚪 Départs : solde remis à 0
# ============================================================

async def handle_departure(guild: discord.Guild, user_id: int) -> int:
    """Remet à 0 le solde d'un membre parti, vide son inventaire et le journalise.

    Renvoie le montant perdu.
    """
    from utils.managers.eco_shop_manager import clear_member_purchases
    lost = await wipe_member(guild.id, user_id)
    items_lost = await clear_member_purchases(guild.id, user_id)
    if lost or items_lost:
        await log_departure(guild, user_id, lost, items_lost)
    return lost


def member_cache_complete(guild: discord.Guild) -> bool:
    """True si le bot connaît TOUS les membres du serveur (sinon on ne purge rien)."""
    if not guild.chunked:
        return False
    member_count = guild.member_count or 0
    return len(guild.members) >= member_count


async def reconcile_departures(guild: discord.Guild) -> int:
    """Remet à 0 les membres partis pendant que le bot était hors ligne.

    Ne fait RIEN si la liste des membres n'est pas complète : un membre
    absent du cache n'est pas forcément parti. Un seul log groupé.
    """
    if not member_cache_complete(guild):
        return 0
    from utils.managers.eco_shop_manager import clear_member_purchases, users_with_active_purchases
    present = {m.id for m in guild.members}
    departed = set(await find_departed(guild.id, present))
    departed |= {uid for uid in await users_with_active_purchases(guild.id) if uid not in present}
    wiped = []
    for user_id in sorted(departed):
        lost = await wipe_member(guild.id, user_id)
        items_lost = await clear_member_purchases(guild.id, user_id)
        if lost or items_lost:
            wiped.append((user_id, lost))
    if wiped:
        await log_offline_departures(guild, wiped)
    return len(wiped)


# ============================================================
# 💸 Dons (/eco pay)
# ============================================================

async def log_transfer(guild: discord.Guild, result, *, message: Optional[str] = None) -> None:
    """Don entre membres (/eco pay). `result` : EcoTransferResult."""
    cfg = await load_eco_config(guild.id)
    lines = [
        f"**De** : <@{result.sender_id}> (`{result.sender_id}`)",
        f"**À** : <@{result.receiver_id}> (`{result.receiver_id}`)",
        f"**Montant** : {money(result.amount, cfg)}",
        f"**Soldes** : envoyeur {money(result.sender_old, cfg)} ➜ {money(result.sender_new, cfg)} · "
        f"receveur {money(result.receiver_old, cfg)} ➜ {money(result.receiver_new, cfg)}",
    ]
    if message:
        lines.append(f"**Message** : {discord.utils.escape_markdown(message)}")
    await send_eco_log(guild, "💸 Don entre membres", lines, cfg=cfg, color=COLOR_INFO)


# ============================================================
# 🛒 Boutique
# ============================================================

def _item_title(name: str, emoji: Optional[str]) -> str:
    safe = discord.utils.escape_markdown(name)
    return f"{emoji} {safe}" if emoji else safe


async def log_purchase(guild: discord.Guild, user_id: int, result) -> None:
    """Achat en boutique. `result` : eco_shop_manager.PurchaseResult."""
    cfg = await load_eco_config(guild.id)
    p = result.purchase
    lines = [
        f"**Membre** : <@{user_id}> (`{user_id}`)",
        f"**Article** : {_item_title(p['item_name'], p['item_emoji'])}",
        f"**Prix** : {money(p['price'], cfg)}",
        f"**Solde** : {money(result.old_balance, cfg)} ➜ **{money(result.new_balance, cfg)}**",
    ]
    if p.get("role_id"):
        lines.append(f"**Rôle** : <@&{p['role_id']}>")
    if p.get("expires_at"):
        lines.append(f"**Fin** : <t:{int(p['expires_at'].timestamp())}:f>")
    await send_eco_log(guild, "🛒 Achat en boutique", lines, cfg=cfg, color=COLOR_SHOP)


async def log_refund(guild: discord.Guild, user_id: int, purchase: dict, reason: str) -> None:
    cfg = await load_eco_config(guild.id)
    lines = [
        f"**Membre** : <@{user_id}> (`{user_id}`)",
        f"**Article** : {_item_title(purchase['item_name'], purchase['item_emoji'])}",
        f"**Remboursé** : {money(purchase['price'], cfg)}",
    ]
    if code(reason):
        lines.append(f"**Raison** : {code(reason)}")
    await send_eco_log(guild, "↩️ Achat remboursé", lines, cfg=cfg, color=COLOR_INFO)


async def log_item_use(guild: discord.Guild, user_id: int, purchase: dict) -> bool:
    """Un membre utilise un objet : demande envoyée au staff. False si aucun salon."""
    lines = [
        f"**Membre** : <@{user_id}> (`{user_id}`)",
        f"**Objet utilisé** : {_item_title(purchase['item_name'], purchase['item_emoji'])}",
        f"-# Achat n°{purchase['id']} · à traiter par le staff.",
    ]
    return await send_eco_log(guild, "📦 Utilisation d'un objet", lines, color=COLOR_WARN)


async def log_role_expired(guild: discord.Guild, purchase: dict, *, removed: bool) -> None:
    lines = [
        f"**Membre** : <@{purchase['user_id']}> (`{purchase['user_id']}`)",
        f"**Article** : {_item_title(purchase['item_name'], purchase['item_emoji'])}",
        f"**Rôle** : <@&{purchase['role_id']}>",
    ]
    if not removed:
        lines.append("`⚠️` Je n'ai pas pu retirer le rôle : à retirer à la main.")
    await send_eco_log(guild, "⏳ Rôle temporaire terminé", lines,
                       color=COLOR_INFO if removed else COLOR_WARN)


async def log_shop_change(guild: discord.Guild, actor_id: int, change: str) -> None:
    """Création / modification / suppression d'un article (/eco articles)."""
    await send_eco_log(guild, "🛒 Boutique modifiée", [f"**Par** : <@{actor_id}>", change], color=COLOR_SHOP,
                       default_emoji="🛒")


# ============================================================
# 🎒 Inventaires (/eco inv_admin) et drops (/eco drop)
# ============================================================

def _items_lines(purchases: list[dict], limit: int = 15) -> list[str]:
    lines = [f"`📦` {_item_title(p['item_name'], p.get('item_emoji'))}" for p in purchases[:limit]]
    if len(purchases) > limit:
        lines.append(f"-# … et {len(purchases) - limit} autre(s).")
    return lines


async def log_inventory_change(guild: discord.Guild, *, actor_id: int, target_id: int, action: str,
                               purchases: list[dict]) -> None:
    """/eco inv_admin : `action` = "add" / "remove" / "reset"."""
    titles = {
        "add": ("🎒 Article ajouté à un inventaire", COLOR_ADD),
        "remove": ("🎒 Article retiré d'un inventaire", COLOR_REMOVE),
        "reset": ("🎒 Inventaire réinitialisé", COLOR_REMOVE),
    }
    title, color = titles[action]
    lines = [f"**Membre** : <@{target_id}> (`{target_id}`)", f"**Par** : <@{actor_id}>"]
    if action == "reset":
        lines.append(f"**Éléments retirés** : {len(purchases)}")
    lines += _items_lines(purchases)
    await send_eco_log(guild, title, lines, color=color)


async def log_drop(guild: discord.Guild, *, actor_id: int, channel_id: int, reward: str, winners_max: int,
                   expires_at) -> None:
    lines = [
        f"**Par** : <@{actor_id}>",
        f"**Salon** : <#{channel_id}>",
        f"**Récompense** : {reward}",
        f"**Gagnants** : {winners_max}",
        f"**Fin** : <t:{int(expires_at.timestamp())}:R>",
    ]
    await send_eco_log(guild, "🎉 Drop lancé", lines, color=COLOR_INFO)


async def log_drop_claim(guild: discord.Guild, *, user_id: int, reward: str, drop_id: int) -> None:
    lines = [f"**Membre** : <@{user_id}> (`{user_id}`)", f"**Récompense** : {reward}", f"-# Drop n°{drop_id}"]
    await send_eco_log(guild, "🎉 Drop récupéré", lines, color=COLOR_ADD)
