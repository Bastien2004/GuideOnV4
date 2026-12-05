"""
views/eco/shop_view.py — Interface de la boutique (/eco shop).

Tout est privé (message éphémère, visible uniquement par le membre) et se
passe dans un seul message qui change de page :

  Catalogue  : titre / description générale + stats (nombre d'articles,
               le plus vendu, ton solde) / menu des articles / pied.
  Fiche      : un article (effet, description, prix, conditions, solde
               avant → après, ce qui empêche l'achat le cas échéant) avec
               « Acheter » et « Retour ».
  Résultat   : achat effectué (ou refus / remboursement) avec « Retour à
               la boutique ».

Personnalisation (/eco config_shop, 2026-12) : titre, description, couleur
de la barre et image (Gold+) du catalogue ; texte GuideOn par défaut.
L'image est recadrée en bannière 3:1 par le bot (utils/image_banner.py) et
envoyée en pièce jointe avec le message : une image très haute n'écrase plus
l'interface. Si le recadrage échoue, l'image d'origine est affichée. La
couleur s'applique à toutes les pages de la boutique.

Une seule vue (EcoShopView) reconstruit ses composants à chaque page : pas
d'ancien écran qui expirerait par-dessus le nouveau. L'achat réel est fait
par eco_shop_manager.purchase(), qui refait toutes les vérifications ; le
rôle est donné ensuite et l'achat est remboursé automatiquement si Discord
refuse.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord import ButtonStyle, Interaction, MediaGalleryItem, SelectOption
from discord.ui import ActionRow, Button, Container, MediaGallery, Select, Separator, TextDisplay

from utils.managers.eco_log_manager import log_purchase, log_refund
from utils.managers.eco_manager import DAILY_COOLDOWN, EcoError, _as_aware_utc, get_balance, load_eco_config, money
from utils.managers.eco_shop_manager import (
    TYPE_LABELS,
    best_seller,
    check_purchase,
    get_item,
    list_items,
    purchase,
    refund_purchase,
    select_emoji,
    shop_role_problem,
)

from views._components.base_view import BaseLayoutView
from views.eco.shop_common import boost_label, item_conditions, item_effect, item_title, safe_text
from views.eco.eco_style import ECO_COLOR, eco_container

log = logging.getLogger(__name__)


# ============================================================
# 😂 Emojis
# ============================================================

EMOJI_SHOP = "<:magasin:1558435175862509681>"
EMOJI_VALIDER = "<:valider:1495444292867723284>"
EMOJI_ERREUR = "<:erreur:1495443907281031359>"
EMOJI_BACK = "<:retour:1515658955190308995>"


# ============================================================
# ⚙️ Paramètres
# ============================================================

SHOP_TIMEOUT = 600
NO_PING = discord.AllowedMentions.none()


# ============================================================
# 🧰 Outils
# ============================================================

def _sellable(guild: discord.Guild, item: dict, exp_enabled: bool) -> bool:
    """Retire du catalogue ce qui ne peut pas fonctionner : rôle supprimé, boost d'EXP sans système d'EXP."""

    if item["type"] in ("role", "temp_role"):
        return item.get("role_id") is not None and guild.get_role(item["role_id"]) is not None
    if item["type"] == "boost" and item.get("boost_target") == "exp":
        return exp_enabled
    return True


async def _exp_enabled(guild_id: int) -> bool:
    from utils.managers.exp_manager import load_exp_config
    try:
        return bool((await load_exp_config(guild_id)).get("enabled", False))
    except Exception:
        return False


def _type_text(item: dict) -> str:
    return boost_label(item.get("boost_target")) if item["type"] == "boost" else TYPE_LABELS[item["type"]][0]


def _option_price(item: dict, cfg: dict) -> str:
    """Prix lisible dans un menu."""

    if cfg["currency_symbol"].startswith("<"):
        return f"{item['price']:,} {cfg['currency_name']}".replace(",", " ")
    return money(item["price"], cfg)


def _boost_note(item: dict, last_daily_at) -> Optional[str]:
    """Boost : prévient si le boost se terminerait avant le prochain /eco daily (il ne servirait à rien)."""

    if item["type"] != "boost" or not item.get("duration_seconds"):
        return None
    
    if item.get("boost_target") == "exp":
        return "💡 Tes gains d'**EXP** (messages et vocal) seront multipliés dès l'achat."
    
    now = datetime.now(timezone.utc)
    boost_end = now + timedelta(seconds=item["duration_seconds"])
    next_daily = _as_aware_utc(last_daily_at) + DAILY_COOLDOWN if last_daily_at else now

    if next_daily > boost_end:
        return (f"⚠️ Ta prochaine récompense quotidienne n'est disponible que <t:{int(next_daily.timestamp())}:R> : "
                "ce boost sera **terminé** avant, il ne te rapporterait rien.")
    if next_daily <= now:
        return "💡 Ton /eco daily est disponible : fais-le **après** l'achat pour profiter du boost."
    return f"💡 Ton prochain /eco daily (<t:{int(next_daily.timestamp())}:R>) profitera du boost."


async def purchase_problem(guild: discord.Guild, member, item: Optional[dict], balance: int, cfg: dict) -> Optional[str]:
    """Ce qui empêche ce membre d'acheter l'article (None si l'achat est possible)."""
    if item is None or not item["enabled"]:
        return "Cet article n'est **plus disponible**."
    if item["type"] in ("role", "temp_role"):
        problem = shop_role_problem(guild, guild.get_role(item["role_id"]) if item.get("role_id") else None)
        if problem:
            log.warning("[ECO_SHOP] Article %s : rôle invendable (%s)", item["id"], problem)
            return "Article **temporairement indisponible** (rôle mal configuré) : préviens un administrateur."
    if item["type"] == "boost" and item.get("boost_target") == "exp" and not await _exp_enabled(guild.id):
        return "Le système d'**EXP** est désactivé sur ce serveur : ce boost ne rapporterait rien."
    problem = await check_purchase(guild.id, member.id, item, member_role_ids=[r.id for r in getattr(member, "roles", [])])
    if problem:
        return problem
    if balance < item["price"]:
        return f"Il te manque **{money(item['price'] - balance, cfg)}**."
    return None


# ============================================================
# 🎨 Personnalisation (/eco config_shop)
# ============================================================

DEFAULT_SHOP_TITLE = "Boutique du serveur"


def shop_title(cfg: dict) -> str:
    return safe_text(cfg.get("shop_title")) or DEFAULT_SHOP_TITLE


def default_shop_description(cfg: dict) -> str:
    return (
        f"Échange tes **{safe_text(cfg['currency_name'])}** contre des **rôles**, des **objets** et des **boosts** !\n"
        "Découvre la liste des **articles** en __vente__ avec le menu ci-dessous."
    )


def shop_description(cfg: dict) -> str:
    """Description personnalisée (mise en forme gardée, mentions neutralisées) ou texte GuideOn."""
    custom = (cfg.get("shop_description") or "").strip()
    return discord.utils.escape_mentions(custom) if custom else default_shop_description(cfg)


def shop_image(cfg: dict, guild_id: int) -> Optional[str]:
    """Image du catalogue : seulement si le serveur est Gold+ (sinon gardée en base, non affichée)."""
    url = cfg.get("shop_image_url")
    if not url:
        return None
    from utils.boutique.gold_manager import is_gold
    try:
        return url if is_gold(guild_id) else None
    except Exception:
        return None


# ============================================================
# 🛒 Vue de la boutique (privée)
# ============================================================

BANNER_STEM = "boutique"


class EcoShopView(BaseLayoutView):
    """Interface de la boutique du serveur."""

    def files(self) -> list[discord.File]:
        """Pièces jointes du 1er envoi (bannière recadrée), [] sinon."""
        if not self.banner:
            return []
        from utils.image_banner import banner_file
        return [banner_file(self.banner, BANNER_STEM)]

    def __init__(self, *, guild: discord.Guild, member: discord.abc.User):
        super().__init__(owner_id=member.id, timeout=SHOP_TIMEOUT)
        self.guild, self.member = guild, member
        self.cfg: dict = {}
        self.items: list[dict] = []
        self.balance = 0
        self.last_daily_at = None
        self.best: Optional[tuple[dict, int]] = None
        self.item: Optional[dict] = None
        self._buying = False
        # Bannière recadrée (octets, extension), envoyée en pièce jointe avec le
        # 1er message ; les pages suivantes y font référence (attachment://).
        self.banner: Optional[tuple[bytes, str]] = None

    # ---------- données ----------

    async def load(self) -> None:
        self.cfg = await load_eco_config(self.guild.id)
        exp_on = await _exp_enabled(self.guild.id)
        self.items = [i for i in await list_items(self.guild.id, enabled_only=True) if _sellable(self.guild, i, exp_on)]
        account = await get_balance(self.guild.id, self.member.id)
        self.balance, self.last_daily_at = account["balance"], account.get("last_daily_at")
        best = await best_seller(self.guild.id, [i["id"] for i in self.items])
        self.best = None
        if best:
            item = next((i for i in self.items if i["id"] == best[0]), None)
            self.best = (item, best[1]) if item else None

    # ---------- pages ----------

    def _frame(self, title: str) -> Container:
        color = self.cfg.get("shop_color") if self.cfg else None
        container = eco_container(accent_colour=discord.Colour(color) if color is not None else ECO_COLOR)
        container.add_item(TextDisplay(title))
        container.add_item(Separator())
        return container

    def _footer(self, container: Container) -> None:
        container.add_item(Separator())
        container.add_item(TextDisplay("GuideOn Studio"))
        self.add_item(container)

    def show_catalogue(self) -> None:
        self.clear_items()
        self.item = None
        cfg = self.cfg
        c = self._frame(f"# {EMOJI_SHOP} {shop_title(cfg)}")
        image = shop_image(cfg, self.guild.id)
        if image:
            media = f"attachment://{BANNER_STEM}.{self.banner[1]}" if self.banner else image
            c.add_item(MediaGallery(MediaGalleryItem(media=media)))

        stats = [f"🛒 **{len(self.items)}** article{'s' if len(self.items) > 1 else ''} en vente."]
        if self.best:
            item, sales = self.best
            stats.append(f"🔥 Le plus vendu : {item_title(item)}.")
        stats.append(f"💰 Ton solde : **{money(self.balance, cfg)}**.")
        
        c.add_item(TextDisplay(
            shop_description(cfg) + "\n\n" + "\n".join(f"➥ {line}" for line in stats)
        ))
        c.add_item(Separator())

        if self.items:
            select = Select(placeholder="🛒 Choisir un article", min_values=1, max_values=1, options=[
                SelectOption(
                    label=i["name"][:100],
                    value=str(i["id"]),
                    description=(f"{_option_price(i, cfg)} · {_type_text(i)}"
                                 + (" · Épuisé" if i.get("stock") is not None and i["stock"] <= 0 else ""))[:100],
                    emoji=select_emoji(i.get("emoji")),
                )
                for i in self.items[:25]
            ])
            select.callback = self._on_select
            c.add_item(ActionRow(select))
        else:
            c.add_item(TextDisplay("-# 🐦 Aucun article en vente pour l'instant."))
        self._footer(c)

    async def show_item(self, item_id: int) -> None:
        self.clear_items()
        cfg = self.cfg
        item = await get_item(self.guild.id, item_id)
        self.item = item
        if item is None or not item["enabled"]:
            self._show_message(f"# {EMOJI_ERREUR} Article indisponible", "Cet article n'est **plus en vente**.")
            return

        problem = await purchase_problem(self.guild, self.member, item, self.balance, cfg)
        c = self._frame(f"# {item_title(item)}")
        
        c.add_item(TextDisplay(item_effect(item, self.guild)))
        if item.get("description"):
            c.add_item(TextDisplay(safe_text(item["description"])))
        lines = [f"💰 **Prix** : {money(item['price'], cfg)}"]
        cond = item_conditions(item)
        if cond:
            lines.append("📋 " + " · ".join(cond))
        if problem is None:
            lines.append(f"-# ➥ Ton solde : {money(self.balance, cfg)} ➜ **{money(self.balance - item['price'], cfg)}**")
            note = _boost_note(item, self.last_daily_at)
            if note:
                lines.append(note)
        else:
            lines.append(f"\n{EMOJI_ERREUR} {problem}")
        c.add_item(TextDisplay("\n".join(lines)))
        c.add_item(Separator())

        buy = Button(label="Acheter", style=ButtonStyle.success, emoji=EMOJI_VALIDER, disabled=problem is not None)
        buy.callback = self._on_buy
        back = Button(label="Retour", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
        back.callback = self._on_back
        c.add_item(ActionRow(buy, back))
        self._footer(c)

    def _show_message(self, title: str, text: str) -> None:
        self.clear_items()
        c = self._frame(title)
        c.add_item(TextDisplay(text))
        c.add_item(Separator())
        back = Button(label="Retour à la boutique", style=ButtonStyle.secondary, emoji=EMOJI_BACK)
        back.callback = self._on_back
        c.add_item(ActionRow(back))
        self._footer(c)

    def _show_success(self, result) -> None:
        p, cfg = result.purchase, self.cfg
        lines = [f"Tu as acheté {item_title(p, name_key='item_name', emoji_key='item_emoji')} "
                 f"pour **{money(p['price'], cfg)}**."]
        if p["item_type"] == "role":
            lines.append(f"🎭 Le rôle <@&{p['role_id']}> t'a été donné.")
        elif p["item_type"] == "temp_role":
            lines.append(f"⏳ Le rôle <@&{p['role_id']}> t'a été donné jusqu'à <t:{int(p['expires_at'].timestamp())}:f>.")
        elif p["item_type"] == "boost":
            what = "Tes gains d'EXP sont multipliés" if p.get("boost_target") == "exp" else "Ton /eco daily est multiplié"
            lines.append(f"🚀 {what} par **{p['multiplier']}** jusqu'à <t:{int(p['expires_at'].timestamp())}:f>.")
        else:
            lines.append("📦 L'objet est rangé dans ton **/eco inventaire**"
                         + (" : utilise-le quand tu veux." if p["usable"] else "."))
        lines.append(f"-# ➥ Nouveau solde : **{money(result.new_balance, cfg)}**")
        self._show_message(f"# {EMOJI_VALIDER} Achat effectué", "\n".join(lines))

    # ---------- callbacks ----------

    async def _update(self, interaction: Interaction) -> None:
        if interaction.response.is_done():
            await interaction.edit_original_response(view=self, allowed_mentions=NO_PING)
        else:
            await interaction.response.edit_message(view=self, allowed_mentions=NO_PING)

    async def _on_select(self, interaction: Interaction) -> None:
        await self.show_item(int(interaction.data["values"][0]))
        await self._update(interaction)

    async def _on_back(self, interaction: Interaction) -> None:
        await self.load()
        self.show_catalogue()
        await self._update(interaction)

    async def _on_buy(self, interaction: Interaction) -> None:
        if self._buying or self.item is None:
            await interaction.response.defer()
            return
        self._buying = True
        try:
            await self._buy(interaction, self.item)
        finally:
            self._buying = False

    async def _buy(self, interaction: Interaction, item: dict) -> None:
        guild = self.guild
        member = guild.get_member(self.member.id) or interaction.user
        role_ids = [r.id for r in getattr(member, "roles", [])]
        try:
            result = await purchase(guild.id, member.id, item["id"], member_role_ids=role_ids, expected_price=item["price"])
        except EcoError as exc:
            self._show_message(f"# {EMOJI_ERREUR} Achat impossible", str(exc))
            await self._update(interaction)
            return
        except Exception:
            log.exception("[ECO_SHOP] Achat échoué (guild=%s, user=%s, item=%s)", guild.id, member.id, item["id"])
            self._show_message(f"# {EMOJI_ERREUR} Achat impossible", "Une erreur est survenue. Réessaie plus tard.")
            await self._update(interaction)
            return

        self.balance = result.new_balance
        p = result.purchase
        if p.get("role_id"):
            await interaction.response.defer()
            role = guild.get_role(p["role_id"])
            problem = shop_role_problem(guild, role)
            if problem is None:
                try:
                    await member.add_roles(role, reason=f"Boutique : achat de {p['item_name']}")
                except discord.HTTPException:
                    problem = "Discord a refusé l'attribution du rôle."
            if problem is not None:
                new_balance = await refund_purchase(guild.id, p["id"], reason="rôle impossible à donner")
                await log_refund(guild, member.id, p, "rôle impossible à donner")
                self.balance = new_balance if new_balance is not None else result.old_balance
                self._show_message(
                    f"# {EMOJI_ERREUR} Achat remboursé",
                    "Je n'ai pas pu te donner le **rôle** : tu as été **remboursé**.\n"
                    f"-# ➥ Solde : {money(self.balance, self.cfg)}.",
                )
                await self._update(interaction)
                return

        self._show_success(result)
        await self._update(interaction)
        await log_purchase(guild, member.id, result)


async def build_shop_view(guild: discord.Guild, member: discord.abc.User) -> Optional[EcoShopView]:
    """Boutique privée de ce membre, ou None si aucun article n'est en vente.

    À envoyer AVEC ses pièces jointes : `files=view.files()` (bannière recadrée).
    """
    view = EcoShopView(guild=guild, member=member)
    await view.load()
    if not view.items:
        return None
    image = shop_image(view.cfg, guild.id)
    if image:
        from utils.image_banner import banner_from_url
        view.banner = await banner_from_url(image)
    view.show_catalogue()
    return view