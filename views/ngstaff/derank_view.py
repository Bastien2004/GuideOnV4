"""
views/ngstaff/derank_view.py — Confirmation du derank staff, multi-serveurs
(ex-views/alpha/derank_view.py).

Extrait à l'origine de cogs/alpha/derank.py (supprimé depuis) : la logique
métier (calcul de l'état cible, persistance DB, rôles Discord, pseudo,
annonces) vit dans utils/ng_derank_logic.py, appelé ici une fois
l'utilisateur confirmé.

Branché sur BaseLayoutView (owner_id=l'auteur de la commande) : c'est une
confirmation strictement personnelle (envoyée en followup éphémère), donc le
cas d'usage exact pour lequel BaseLayoutView apporte tout (restriction au bon
utilisateur, on_error structuré, on_timeout qui désactive les boutons) sans
aucune contrepartie.
"""
from __future__ import annotations

import logging

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, Separator, TextDisplay

from utils.container_universel import success_container, warning_container
from utils.db.models.staff_grades import GRADE_LABELS
from utils.ng_derank_logic import execute_derank, guard_message, secondary_dict
from views._components.base_view import BaseLayoutView
from utils.system_colors import system_container

log = logging.getLogger(__name__)


class DerankConfirmView(BaseLayoutView):
    """Confirmation avant l'exécution d'un derank (complet, staff, ou un statut secondaire)."""

    def __init__(
        self, membre: discord.Member, member_data: dict, cfg: dict, guild_id: int, role: str,
        *, owner_id: int, server: str, statut_defs: list[dict] | None = None,
    ) -> None:
        """Création de l'interface de confirmation du derank.

        `statut_defs` : définitions des statuts du serveur (ng_statut_manager.
        list_statut_defs), résolues par l'appelant AVANT construction — cette
        view est construite de façon synchrone (__init__ -> _build), elle ne
        peut pas faire l'appel DB async elle-même (Paul, 2026-08-22).
        """
        super().__init__(owner_id=owner_id, timeout=120)
        self.membre = membre
        self.data = member_data
        self.cfg = cfg
        self.guild_id = guild_id
        self.role = role
        self.server = server
        self.statut_defs = statut_defs or []
        self._build()

    def _build(self) -> None:
        d = self.data
        role = self.role
        grade = d["grade"]
        label = GRADE_LABELS.get(grade, grade) if grade else None
        secondary = secondary_dict(d, self.statut_defs)
        active_statuses = [sd["label"] for sd in self.statut_defs if secondary[sd["key"]]]

        if role == "complet":
            extras = f" + {' + '.join(active_statuses)}" if active_statuses else ""
            grade_part = label if label else (active_statuses[0] if active_statuses else "—")
            desc = (
                f"Confirmer le **derank complet** de **{d['pseudo_jeu']}** (<@{d['discord_id']}>) ?\n\n"
                f"Statut actuel : **{grade_part}**{extras if label else ''}\n"
                "-# Rôles retirés, pseudo réinitialisé, retiré du stafflist."
            )

        elif role == "staff":
            if not grade:
                desc = f"**{d['pseudo_jeu']}** n'a **aucun grade staff** à retirer."
            else:
                remaining = ", ".join(active_statuses) if active_statuses else None
                desc = (
                    f"Retirer le grade **{label}** de **{d['pseudo_jeu']}** (<@{d['discord_id']}>) ?\n"
                    + (f"(Conservera : {remaining}.)\n" if remaining else "")
                    + "-# Rôle Discord retiré, pseudo et stafflist mis à jour."
                )

        else:  # statut secondaire (clé dynamique, ex : journaliste/affilie/builder sur Alpha)
            meta = next((sd for sd in self.statut_defs if sd["key"] == role), None)
            meta_label = meta["label"] if meta else role
            if not secondary.get(role, False):
                desc = f"**{d['pseudo_jeu']}** n'est pas **{meta_label}**."
            else:
                remaining_parts = []
                if grade:
                    remaining_parts.append(label)
                remaining_parts += [sd["label"] for sd in self.statut_defs if sd["key"] != role and secondary[sd["key"]]]
                remaining = ", ".join(remaining_parts) if remaining_parts else None
                desc = (
                    f"Confirmer le retrait du statut **{meta_label}** de **{d['pseudo_jeu']}** (<@{d['discord_id']}>) ?\n"
                    + (f"(Conservera : {remaining}.)\n" if remaining else "")
                    + "-# Rôle Discord retiré, pseudo et stafflist mis à jour."
                )

        c = system_container("ng")
        c.add_item(TextDisplay("# ⚠️ Confirmation de derank"))
        c.add_item(Separator())
        c.add_item(TextDisplay(desc))
        c.add_item(Separator())

        # Note : l'emoji va dans le paramètre `emoji=`, pas dans `label=`
        # (Discord n'interprète pas les shortcodes d'emoji personnalisé à
        # l'intérieur du texte d'un label de bouton — corrigé au passage).
        btn_confirm = Button(
            label="Confirmer",
            style=ButtonStyle.danger,
            emoji="<:valider:1495444292867723284>",
        )
        btn_cancel = Button(
            label="Annuler",
            style=ButtonStyle.secondary,
            emoji="<:annuler:1495444256754761979>",
        )
        btn_confirm.callback = self._on_confirm
        btn_cancel.callback = self._on_cancel
        c.add_item(ActionRow(btn_confirm, btn_cancel))
        self.add_item(c)

    async def _on_confirm(self, interaction: Interaction) -> None:
        """Exécute le derank confirmé."""
        await interaction.response.defer()

        d = self.data
        role = self.role
        secondary = secondary_dict(d, self.statut_defs)

        # ── Garde-fous : rien à faire ────────────────────────
        warning = guard_message(role, d["pseudo_jeu"], d["grade"], secondary, self.statut_defs)
        if warning:
            await interaction.edit_original_response(view=warning_container(warning))
            self.stop()
            return

        await execute_derank(
            interaction.client, self.membre, d, self.cfg, self.guild_id, role, server=self.server,
        )

        await interaction.edit_original_response(view=success_container(f"**{d['pseudo_jeu']}** a été derank."))
        self.stop()

    async def _on_cancel(self, interaction: Interaction) -> None:
        await interaction.response.edit_message(view=warning_container("Le **processus** de derank a été __annulé__."))
        self.stop()