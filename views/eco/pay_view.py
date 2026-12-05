"""
views/eco/pay_view.py — Confirmation d'un don /eco pay.

Tout est discret : la confirmation est éphémère (visible uniquement par
l'envoyeur), le receveur est prévenu en MP et le don part dans les logs
économie. Le don n'est réellement effectué qu'au clic sur « Confirmer » :
les vérifications (dons activés, receveur toujours sur le serveur, solde
suffisant) sont refaites à ce moment-là.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, LayoutView, Separator, TextDisplay

from utils.container_universel import error_container
from views.eco.eco_style import eco_container, info_container
from utils.managers.eco_log_manager import log_transfer
from utils.managers.eco_manager import EcoError, EcoTransferResult, load_eco_config, money, transfer

from views._components.base_view import BaseLayoutView

log = logging.getLogger(__name__)

PAY_CONFIRM_TIMEOUT = 60
EMOJI_VALIDER = "<:valider:1495444292867723284>"
EMOJI_ANNULER = "<:annuler:1495444256754761979>"


def _quote(message: str) -> str:
    """Message du don, échappé et cité (plusieurs lignes possibles)."""
    safe = discord.utils.escape_markdown(discord.utils.escape_mentions(message))
    return "\n".join(f"> {line}" for line in safe.splitlines() or [""])


# ============================================================
# 💌 MP au receveur
# ============================================================

def build_receiver_dm(guild: discord.Guild, sender: discord.abc.User, result: EcoTransferResult,
                      cfg: dict, message: Optional[str]) -> LayoutView:
    view = LayoutView(timeout=None)
    container = eco_container()
    container.add_item(TextDisplay("# 💸 Tu as reçu un don !"))
    container.add_item(Separator())
    body = (
        f"**{discord.utils.escape_markdown(sender.display_name)}** t'a envoyé **{money(result.amount, cfg)}** "
        f"sur **{discord.utils.escape_markdown(guild.name)}**."
    )
    if message:
        body += f"\n{_quote(message)}"
    body += f"\n-# ➥ Nouveau solde : **{money(result.receiver_new, cfg)}**"
    container.add_item(TextDisplay(body))
    container.add_item(Separator())
    container.add_item(TextDisplay(f"-# {cfg['currency_name']} · GuideOn Studio"))
    view.add_item(container)
    return view


# ============================================================
# 🧩 Vue de confirmation
# ============================================================

class EcoPayConfirmView(BaseLayoutView):
    """Récapitulatif du don + boutons Confirmer / Annuler (envoyeur uniquement)."""

    def __init__(self, *, guild: discord.Guild, sender: discord.abc.User, receiver: discord.abc.User,
                 amount: int, balance: int, cfg: dict, message: Optional[str] = None):
        super().__init__(owner_id=sender.id, timeout=PAY_CONFIRM_TIMEOUT)
        self.guild, self.sender, self.receiver = guild, sender, receiver
        self.amount, self.balance, self.cfg, self.message_text = amount, balance, cfg, message
        self._handled = False  # anti double clic

        container = eco_container()
        container.add_item(TextDisplay("# 💸 Confirmer le don"))
        container.add_item(Separator())
        lines = [
            f"**Pour** : {receiver.mention} (`{receiver.id}`)",
            f"**Montant** : **{money(amount, cfg)}**",
        ]
        if message:
            lines.append(f"**Message** :\n{_quote(message)}")
        lines.append(f"-# ➥ Ton solde : {money(balance, cfg)} ➜ **{money(balance - amount, cfg)}**")
        container.add_item(TextDisplay("\n".join(lines)))
        container.add_item(Separator())

        self.btn_confirm = Button(label="Confirmer", style=ButtonStyle.success, emoji=EMOJI_VALIDER)
        self.btn_confirm.callback = self._on_confirm
        self.btn_cancel = Button(label="Annuler", style=ButtonStyle.secondary, emoji=EMOJI_ANNULER)
        self.btn_cancel.callback = self._on_cancel
        container.add_item(ActionRow(self.btn_confirm, self.btn_cancel))
        container.add_item(TextDisplay(f"-# Expire <t:{int(discord.utils.utcnow().timestamp()) + PAY_CONFIRM_TIMEOUT}:R>"))
        self.add_item(container)

    async def _finish(self, interaction: Interaction, view: discord.ui.View) -> None:
        self.stop()
        await interaction.response.edit_message(view=view, allowed_mentions=discord.AllowedMentions.none())

    async def _on_cancel(self, interaction: Interaction) -> None:
        if self._handled:
            await interaction.response.defer()
            return
        self._handled = True
        await self._finish(interaction, info_container("Don **annulé**."))

    async def _on_confirm(self, interaction: Interaction) -> None:
        if self._handled:
            await interaction.response.defer()
            return
        self._handled = True

        # Revérifications au moment du clic.
        cfg = await load_eco_config(self.guild.id)
        if not cfg.get("pay_enabled", True):
            await self._finish(interaction, error_container("Les **dons** ont été désactivés sur ce serveur."))
            return
        if self.guild.get_member(self.receiver.id) is None:
            await self._finish(interaction, error_container("Ce membre n'est **plus sur le serveur**. Don annulé."))
            return

        try:
            result = await transfer(
                self.guild.id, self.sender.id, self.receiver.id, self.amount, message=self.message_text,
            )
        except EcoError as exc:
            await self._finish(interaction, error_container(str(exc)))
            return
        except Exception:
            log.exception("[ECO_PAY] Don échoué (guild=%s, de=%s, à=%s)", self.guild.id, self.sender.id, self.receiver.id)
            await self._finish(interaction, error_container("Impossible d'effectuer le **don**. Réessaie plus tard."))
            return

        done = self._success_view(result, cfg, dm_failed=False)
        await self._finish(interaction, done)

        # MP au receveur (après la réponse : ne bloque pas l'interaction).
        dm_ok = True
        try:
            await self.receiver.send(
                view=build_receiver_dm(self.guild, self.sender, result, cfg, self.message_text),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException):
            dm_ok = False
        if not dm_ok:
            try:
                await interaction.edit_original_response(view=self._success_view(result, cfg, dm_failed=True), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

        await log_transfer(self.guild, result, message=self.message_text)

    def _success_view(self, result: EcoTransferResult, cfg: dict, *, dm_failed: bool) -> LayoutView:
        view = LayoutView(timeout=None)
        container = eco_container()
        container.add_item(TextDisplay("# <:valider:1495444292867723284> Don envoyé"))
        container.add_item(Separator())
        text = (
            f"Tu as envoyé **{money(result.amount, cfg)}** à {self.receiver.mention}.\n"
            f"-# ➥ Nouveau solde : **{money(result.sender_new, cfg)}**"
        )
        if dm_failed:
            text += f"\n-# ⚠️ Je n'ai pas pu prévenir {self.receiver.mention} en MP (MP fermés)."
        container.add_item(TextDisplay(text))
        view.add_item(container)
        return view
