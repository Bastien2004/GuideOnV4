"""
views/eco/drop_view.py — Message public d'un /eco drop et son bouton « Récupérer ».

Le bouton est un DynamicItem (custom_id « eco:drop:<id> ») : il fonctionne
encore après un redémarrage du bot (enregistré par
cogs/events/eco_drop_listener.py).

Récupération (DropClaimButton.callback) :
  1. vérifie que la récompense peut être donnée à ce membre (article :
     rôle déjà possédé, boost déjà actif… ; EXP / invitations : système
     activé) AVANT de réserver une place ;
  2. réserve la place (eco_drop_manager.claim, sûr en cas de clics simultanés) ;
  3. donne la récompense ; si ça échoue, la place est libérée (unclaim) ;
  4. met à jour le message public (gagnants, fermeture quand c'est complet)
     et répond en privé au membre.
"""
from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, DynamicItem, LayoutView, Separator, TextDisplay

from utils.container_universel import error_container
from views.eco.eco_style import eco_container, success_container
from utils.managers import eco_drop_manager as drops
from utils.managers.eco_log_manager import log_drop_claim
from utils.managers.eco_manager import EcoError, credit_drop, load_eco_config, money
from views.eco.shop_common import safe_text

log = logging.getLogger(__name__)

EMOJI_DROP = "🎉"


def drop_custom_id(drop_id: int) -> str:
    return f"eco:drop:{drop_id}"


def reward_label(drop: dict, cfg: dict) -> str:
    """Texte de la récompense (sans mention)."""
    kind, amount = drop["reward_type"], drop.get("amount") or 0
    if kind == "money":
        return f"**{money(amount, cfg)}**"
    if kind == "invites":
        return f"🎟️ **{amount}** invitation{'s' if amount > 1 else ''} bonus"
    if kind == "exp":
        return f"✨ **{amount:,}** EXP".replace(",", " ")
    name = safe_text(drop.get("item_name") or "Article")
    emoji = drop.get("item_emoji")
    return f"{emoji} **{name}**" if emoji else f"📦 **{name}**"


def _winners_line(winners: list[int], n: int) -> str:
    label = "Gagnant" if n == 1 else "Gagnants"
    if not winners:
        return f"`🏆` **{label}** (0/{n})"
    return f"`🏆` **{label}** ({len(winners)}/{n}) : " + ", ".join(f"<@{u}>" for u in winners)


def build_drop_view(drop: dict, cfg: dict, winners: list[int]) -> LayoutView:
    """Message public du drop (ouvert ou terminé).

    Style des logs éco (Paul, 2026-12) : une ligne par info, chacune
    précédée de son emoji entre `…`.
    """
    ended = drop.get("ended_at") is not None
    n = drop["winners_max"]
    view = LayoutView(timeout=None)
    c = eco_container()

    lines = [f"`🎁` **Récompense** : {reward_label(drop, cfg)}"]
    if not ended:
        c.add_item(TextDisplay(f"# {EMOJI_DROP} Drop !"))
        rule = "Le **premier** à cliquer l'emporte !" if n == 1 else f"Les **{n} premiers** à cliquer l'emportent !"
        lines.append(_winners_line(winners, n))
        lines.append(f"`⏳` **Fin** : <t:{int(drop['expires_at'].timestamp())}:R>")
        if drop.get("created_by"):
            lines.append(f"`🛡️` **Par** : <@{drop['created_by']}>")
        lines.append(f"-# `👉` {rule}")
    else:
        c.add_item(TextDisplay(f"# {EMOJI_DROP} Drop terminé"))
        if winners:
            lines.append(_winners_line(winners, n))
        else:
            lines.append("`😔` Personne n'a récupéré ce drop à temps.")
        lines.append(f"`⏳` **Terminé** : <t:{int(drop['ended_at'].timestamp())}:R>")
        if drop.get("created_by"):
            lines.append(f"`🛡️` **Par** : <@{drop['created_by']}>")
    c.add_item(Separator())
    c.add_item(TextDisplay("\n".join(lines)))
    c.add_item(Separator())

    button = DropClaimButton(drop["id"])
    button.item.disabled = ended
    if ended:
        button.item.label = "Terminé"
    c.add_item(ActionRow(button))
    c.add_item(TextDisplay("GuideOn Studio"))
    view.add_item(c)
    return view


# ============================================================
# 🎁 Remise de la récompense
# ============================================================

async def _reward_problem(guild: discord.Guild, member: discord.Member, drop: dict) -> Optional[str]:
    """Pourquoi ce membre ne peut pas recevoir la récompense (None si OK). Lecture seule."""
    kind = drop["reward_type"]
    if kind == "exp":
        from utils.managers.exp_manager import load_exp_config
        if not (await load_exp_config(guild.id)).get("enabled"):
            return "Le système d'**EXP** est désactivé sur ce serveur."
    if kind == "invites":
        from utils.managers.invite_manager import load_invite_config
        if not (await load_invite_config(guild.id)).get("enabled"):
            return "Le système d'**invitations** est désactivé sur ce serveur."
    if kind == "item":
        from utils.managers.eco_shop_manager import check_grant, get_item
        item = await get_item(guild.id, drop["item_id"]) if drop.get("item_id") else None
        if item is None:
            return "L'article de ce drop **n'existe plus**."
        problem = await check_grant(guild.id, member.id, item, member_role_ids=[r.id for r in member.roles])
        if problem:
            return problem.replace("Ce membre a", "Tu as")
    return None


async def give_reward(client, guild: discord.Guild, member: discord.Member, drop: dict) -> Optional[str]:
    """Donne la récompense. None si OK, sinon la raison (rien n'a été donné)."""
    kind, amount = drop["reward_type"], drop.get("amount") or 0
    if kind == "money":
        await credit_drop(guild.id, member.id, amount, drop_id=drop["id"], actor_id=drop.get("created_by"))
        return None
    if kind == "item":
        from utils.eco_inventory import give_granted_role
        from utils.managers.eco_shop_manager import grant_item
        try:
            purchase = await grant_item(guild.id, member.id, drop["item_id"],
                                        member_role_ids=[r.id for r in member.roles], source="drop")
        except EcoError as exc:
            return str(exc).replace("Ce membre a", "Tu as")
        return await give_granted_role(guild, member, purchase, reason=f"Drop n°{drop['id']}")
    if kind == "invites":
        from utils.invite_rewards import sync_reward_role
        from utils.managers.invite_manager import add_invite, load_invite_config
        stats = await add_invite(guild.id, member.id, "bonus", amount)
        try:
            await sync_reward_role(guild, member.id, stats.get("total", 0), await load_invite_config(guild.id))
        except Exception:
            log.exception("[ECO_DROP] Synchro du rôle-récompense d'invitations échouée (guild=%s)", guild.id)
        return None
    if kind == "exp":
        from utils.managers.exp_manager import add_exp, load_exp_config
        result = await add_exp(guild.id, member.id, amount)
        if result.leveled_up:
            cog = client.get_cog("ExpListener") if client is not None else None
            if cog is not None:
                try:
                    await cog._notify_level_up(guild, member, result.old_level, result.new_level,
                                               await load_exp_config(guild.id))
                except Exception:
                    log.exception("[ECO_DROP] Annonce de level-up échouée (guild=%s)", guild.id)
        return None
    return "Récompense inconnue."


async def refresh_message(message, drop: dict) -> None:
    """Met à jour le message public du drop (ne lève jamais)."""
    if message is None:
        return
    try:
        cfg = await load_eco_config(drop["guild_id"])
        winners = await drops.list_claims(drop["id"])
        await message.edit(view=build_drop_view(drop, cfg, winners), allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        log.warning("[ECO_DROP] Mise à jour du message du drop %s impossible", drop["id"])
    except Exception:
        log.exception("[ECO_DROP] Mise à jour du message du drop %s échouée", drop["id"])


class DropClaimButton(DynamicItem[Button], template=r"eco:drop:(?P<id>[0-9]+)"):
    """Bouton « Récupérer » de tous les messages de drop."""

    def __init__(self, drop_id: int) -> None:
        super().__init__(Button(label="Récupérer", emoji="🎁", style=ButtonStyle.success,
                                custom_id=drop_custom_id(drop_id)))
        self.drop_id = drop_id

    @classmethod
    async def from_custom_id(cls, interaction: Interaction, item: Button, match, /) -> "DropClaimButton":
        return cls(int(match["id"]))

    async def callback(self, interaction: Interaction) -> None:
        member = interaction.user
        guild = interaction.guild
        # Hors serveur (pas de rôles) ou bot : rien à faire.
        if guild is None or not hasattr(member, "roles") or getattr(member, "bot", False):
            return
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except (discord.NotFound, discord.HTTPException):
            return

        async def reply(view) -> None:
            await interaction.followup.send(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        # Banni de GuideOn (/dev botban) : pas de récompense (audit 2026-12).
        from utils.gestion_ban import est_banni
        banned, _ = await est_banni(member.id)
        if banned:
            await reply(error_container("Tu es **banni** de l'utilisation de GuideOn."))
            return

        drop = await drops.get_drop(self.drop_id)
        if drop is None or drop["guild_id"] != guild.id:
            await reply(error_container("Ce drop **n'existe plus**."))
            return
        if drop.get("ended_at") is not None:
            await reply(error_container("Trop tard : ce drop est **terminé**."))
            return
        problem = await _reward_problem(guild, member, drop)
        if problem:
            await reply(error_container(problem))
            return

        status, drop_after, _ = await drops.claim(self.drop_id, member.id)
        if status == drops.CLAIM_ALREADY:
            await reply(error_container("Tu as **déjà récupéré** ce drop."))
            return
        if status != drops.CLAIM_OK:
            await reply(error_container("Trop tard : ce drop a **déjà été récupéré**." if status == drops.CLAIM_FULL
                                        else "Trop tard : ce drop est **terminé**."))
            await refresh_message(interaction.message, drop_after or drop)
            return

        try:
            failure = await give_reward(interaction.client, guild, member, drop_after)
        except Exception:
            log.exception("[ECO_DROP] Remise de la récompense échouée (drop=%s, user=%s)", self.drop_id, member.id)
            failure = "Une erreur est survenue, réessaie dans quelques instants."
        if failure:
            await drops.unclaim(self.drop_id, member.id)
            await reply(error_container(f"Récupération **impossible** : {failure}"))
            fresh = await drops.get_drop(self.drop_id)
            await refresh_message(interaction.message, fresh or drop_after)
            return

        cfg = await load_eco_config(guild.id)
        label = reward_label(drop_after, cfg)
        await reply(success_container(f"Bravo, tu as récupéré : {label} !"))
        await refresh_message(interaction.message, drop_after)
        try:
            await log_drop_claim(guild, user_id=member.id, reward=label, drop_id=self.drop_id)
        except Exception:
            log.exception("[ECO_DROP] Log de récupération impossible (guild=%s)", guild.id)


__all__ = ["DropClaimButton", "build_drop_view", "give_reward", "refresh_message", "reward_label"]
