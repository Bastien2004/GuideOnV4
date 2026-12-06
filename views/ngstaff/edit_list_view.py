"""
views/ngstaff/edit_list_view.py — Dashboard CRUD liste staff, multi-serveurs
(ex-views/alpha/edit_list_view.py).

Permet d'ajouter / modifier / supprimer des membres de la liste staff
(DB + rafraîchissement du message stafflist) sans les messages décoratifs
du processus rank/derank.

Flux :
  MainView → [Ajouter | Modifier | Supprimer]
    Ajouter  → UserSelect → _AddOptionsView (grade + statuts, une seule
               étape) → TextModal(pseudo + emoji [+ second pseudo par
               statut concerné]) → save
    Modifier → _MemberSearchModal (recherche par pseudo) → résultats →
               Options (pseudo|grade|emoji|statuts) → TextModal/Grade
               buttons/_StatutManageView → save
    Supprimer→ _MemberSearchModal (recherche par pseudo) → résultats →
               Confirmation (liste les statuts détenus) → delete +
               retrait de tous ses statuts

  Modifier/Supprimer ciblent volontairement un membre déjà présent dans
  la stafflist par une recherche EN BASE (pseudo_jeu), jamais via le
  UserSelect natif de Discord (Paul, 2026-09-28, retour utilisateur avec
  capture d'écran) : un membre dont le compte Discord a depuis été
  supprimé apparaît dans le UserSelect natif comme "@utilisateur-inconnu"
  et sa sélection échoue silencieusement côté client Discord (payload de
  résolution vide/invalide pour un compte disparu) — l'interaction ne
  déclenche même pas notre code, donc rien à corriger côté callback,
  seulement éviter de dépendre de Discord pour désigner QUI on cible.
  "Ajouter" reste sur UserSelect : on n'ajoute jamais un compte qui
  n'existe plus.

Statuts (Paul, 2026-08-23, retour utilisateur — 2e itération : fusionner
grade+statuts dans "Ajouter" au lieu d'une action "🎖️ Statuts" séparée qui
obligeait à re-sélectionner le membre) :
  - "Ajouter" liste TOUS les statuts configurés pour le serveur (multi-select)
    en même temps que les boutons de grade — un ajout peut donc combiner
    grade + statut(s), ou n'avoir QUE des statuts ("🚫 Aucun grade").
  - Aucun effet de bord Discord ici (pas de rôle, pas d'annonce, pas de
    renommage), contrairement à `/ngstaff rank`/`derank` — cf. footer du
    dashboard.
  - Règle de visibilité (identique à views/ngstaff/stafflist_view.py,
    voir `_has_section`) : un statut avec grade → visible via son badge
    emoji dans la section du grade. Un statut SANS grade doit avoir sa
    propre catégorie (`has_stafflist_category` ou `requires_second_pseudo`)
    pour être visible dans `/ngstaff stafflist` — sinon l'attribution est
    BLOQUÉE (dans "Ajouter" et dans "Modifier → Statuts") plutôt que de
    créer un membre invisible silencieusement.
  - "Supprimer" retire aussi toutes les attributions de statuts du membre
    (NGStaffStatut n'a pas de FK vers ng_staff, donc restaient orphelines
    en base sinon).

Pseudo Discord (Paul, 2026-12) :
  - "Modifier → Pseudo" renomme aussi le membre sur Discord
    (« Préfixe | pseudo », même règle que /ngstaff rank — utils/ng_staff_nick.py).
  - "🔄 Pseudos Discord" (dashboard) liste les staffs dont le pseudo Discord
    ne correspond plus à la stafflist (les « oubliés ») et les renomme en
    une fois après confirmation.
"""
from __future__ import annotations

import logging

import discord
from discord import ButtonStyle, Interaction
from discord.ui import ActionRow, Button, LayoutView, Select, Separator, TextDisplay

from utils.container_universel import error_container, success_container, warning_container
from utils.managers.ng_staff_manager import (
    add_staff_member,
    get_staff_member,
    list_staff,
    remove_staff_member,
    update_staff_member,
    upsert_staff_member,
)
from utils.managers.ng_statut_manager import (
    NGStatutError,
    grant_statut,
    list_statut_defs,
    revoke_all_statuts,
    revoke_statut,
)
from utils.db.models.staff_grades import GRADES_ORDER, GRADE_LABELS, GRADE_EMOJIS
from utils.ng_server_display import get_server_display_name
from utils.ng_staff_display import build_member_badges
from utils.ng_staff_nick import find_nick_mismatches, rename_staff_member, sync_staff_nick
from views._components.user_select import UserSelect
from views._components.text_modal import TextModal
from utils.system_colors import system_container

# Refonte multi-serveurs phase 12 : ce fichier servait à l'origine à la fois
# /alpha edit_stafflist_alpha (commande legacy, supprimée depuis) et
# /ngstaff edit_stafflist (server résolu dynamiquement, seul appelant
# restant). Le défaut `server="alpha"` qui existait pour ne pas casser la
# commande legacy n'a plus lieu d'être : `server` est désormais obligatoire
# partout dans ce fichier — tout site d'appel qui l'omettrait doit lever une
# erreur plutôt que de retomber silencieusement sur Alpha (nomenclature et
# robustesse, Paul, 2026-08-22).

log = logging.getLogger(__name__)


def _has_section(statut_def: dict) -> bool:
    """
    Un statut obtient sa propre section dans /ngstaff stafflist s'il a
    `has_stafflist_category` OU `requires_second_pseudo` — copie exacte du
    prédicat `_has_own_category` de views/ngstaff/stafflist_view.py (Paul,
    2026-08-23). Utilisé ici pour BLOQUER l'attribution d'un statut sans
    section à un membre sans grade : un tel membre serait sinon totalement
    invisible dans la stafflist publique (retour utilisateur, même date).
    """
    return bool(statut_def.get("has_stafflist_category") or statut_def.get("requires_second_pseudo"))


# ── Helper retour main ───────────────────────────────────────

async def _back_to_main(interaction: Interaction, owner_id: int, server: str) -> None:
    members = await list_staff(server)
    await interaction.response.edit_message(
        view=EditListView(interaction.guild_id, owner_id, members, server=server)
    )


# ════════════════════════════════════════════════════════════
# 🏠 Vue principale
# ════════════════════════════════════════════════════════════

class EditListView(LayoutView):
    """Dashboard principal : résumé + 3 boutons d'action."""

    def __init__(
        self,
        guild_id: int,
        owner_id: int,
        members: list[dict] | None = None,
        *,
        server: str,
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.members = members or []
        self.server = server
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Seul l'auteur peut utiliser ce menu.", ephemeral=True
            )
            return False
        return True

    def _build(self) -> None:
        total = len(self.members)

        # Stats par grade — grade=None regroupé séparément ("Sans grade",
        # membres existant uniquement via un statut secondaire).
        grade_counts: dict[str | None, int] = {}
        for m in self.members:
            grade_counts[m["grade"]] = grade_counts.get(m["grade"], 0) + 1

        summary_lines = [
            f"• {GRADE_LABELS.get(g, g)} : **{grade_counts[g]}**"
            for g in GRADES_ORDER if g in grade_counts
        ]
        if grade_counts.get(None):
            summary_lines.append(f"• *Sans grade (statut seul)* : **{grade_counts[None]}**")

        # Statuts (Paul, 2026-08-22) : décompte générique par statut détenu
        # (remplace l'ancien comptage figé is_builder uniquement).
        statut_counts: dict[str, dict] = {}
        for m in self.members:
            for s in m.get("statuts", []):
                entry = statut_counts.setdefault(s["key"], {"label": s["label"], "emoji": s.get("emoji"), "count": 0})
                entry["count"] += 1
        for entry in statut_counts.values():
            badge = f"{entry['emoji']} " if entry["emoji"] else ""
            summary_lines.append(f"• {badge}{entry['label']} (cumul) : **{entry['count']}**")

        c = system_container("ng")
        c.add_item(TextDisplay(f"# 📋 Dashboard — Liste Staff {get_server_display_name(self.server)}"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"**{total} membre(s) au total**\n\n"
            + "\n".join(summary_lines)
        ))
        c.add_item(Separator())

        btn_add = Button(label="➕ Ajouter", style=ButtonStyle.success, custom_id="el_add")
        btn_mod = Button(label="✏️ Modifier", style=ButtonStyle.primary, custom_id="el_mod")
        btn_del = Button(label="➖ Supprimer", style=ButtonStyle.danger, custom_id="el_del")
        btn_nick = Button(label="🔄 Pseudos Discord", style=ButtonStyle.secondary, custom_id="el_nick")
        btn_add.callback = self._on_add
        btn_mod.callback = self._on_modify
        btn_del.callback = self._on_remove
        btn_nick.callback = self._on_nick_sync

        c.add_item(ActionRow(btn_add, btn_mod, btn_del, btn_nick))
        c.add_item(TextDisplay(
            "-# GuideOn Studio — sans annonce ni rôle ; seul un changement de pseudo renomme sur Discord"
        ))
        self.add_item(c)

    # ── Navigation ────────────────────────────────────────────

    async def _on_add(self, interaction: Interaction) -> None:
        await interaction.response.edit_message(view=_UserSelectView(
            guild_id=self.guild_id,
            owner_id=self.owner_id,
            title="## ➕ Ajouter un membre",
            desc="Sélectionnez le membre Discord à ajouter à la liste staff.",
            on_select=self._after_select_add,
            server=self.server,
        ))

    async def _on_modify(self, interaction: Interaction) -> None:
        await interaction.response.send_modal(_MemberSearchModal(
            guild_id=self.guild_id,
            owner_id=self.owner_id,
            server=self.server,
            title="✏️ Modifier un membre",
            on_results=self._make_search_handler(
                title="## ✏️ Modifier un membre", on_pick=self._after_select_modify,
            ),
        ))

    async def _on_remove(self, interaction: Interaction) -> None:
        await interaction.response.send_modal(_MemberSearchModal(
            guild_id=self.guild_id,
            owner_id=self.owner_id,
            server=self.server,
            title="➖ Supprimer un membre",
            on_results=self._make_search_handler(
                title="## ➖ Supprimer un membre", on_pick=self._after_select_remove,
            ),
        ))

    async def _on_nick_sync(self, interaction: Interaction) -> None:
        await interaction.response.defer()
        view = await _NickSyncView.create(interaction.guild, self.guild_id, self.owner_id, server=self.server)
        await interaction.edit_original_response(view=view)

    def _make_search_handler(self, *, title: str, on_pick):
        """Fabrique le on_results d'un _MemberSearchModal : 1 seule
        correspondance → saute direct sur on_pick (même contrat qu'un
        ancien UserSelect : liste d'UN seul discord_id) ; 0 ou plusieurs
        → affiche _MemberSearchResultsView pour choisir/affiner."""

        async def handler(interaction: Interaction, matches: list[dict], query: str) -> None:
            await _handle_search_results(
                interaction, matches, query,
                guild_id=self.guild_id, owner_id=self.owner_id, server=self.server,
                title=title, on_pick=on_pick,
            )
        return handler

    # ── Callbacks post-UserSelect ─────────────────────────────

    async def _after_select_add(self, interaction: Interaction, user_ids: list[int]) -> None:
        uid = user_ids[0]
        member = interaction.guild.get_member(uid)
        name = member.display_name if member else f"<@{uid}>"
        statut_defs = await list_statut_defs(self.server)
        await interaction.response.edit_message(
            view=_AddOptionsView(
                guild_id=self.guild_id,
                owner_id=self.owner_id,
                discord_id=uid,
                member_name=name,
                statut_defs=statut_defs,
                on_finalize=self._finalize_add,
                server=self.server,
            )
        )

    async def _finalize_add(
        self, interaction: Interaction, discord_id: int, member_name: str,
        grade: str | None, pseudo: str, emoji: str,
        selected_keys: set[str], second_pseudos: dict[str, str],
    ) -> None:
        # ⏱️ Deferred AVANT tout travail (DB + refresh_staff_message peut
        # désormais éditer/envoyer PLUSIEURS messages Discord depuis le
        # correctif de pagination — largement de quoi dépasser la fenêtre
        # de 3s Discord pour la 1re réponse à une interaction, d'où
        # "Unknown interaction" en prod). deferred_message_update (défaut
        # pour un modal_submit/component) n'affiche aucun indicateur visible
        # — UX identique, juste sans risque de timeout (Paul, 2026-09-27).
        await interaction.response.defer()
        pseudo = pseudo.strip()
        already = await get_staff_member(self.server, discord_id)
        if already:
            await update_staff_member(self.server, discord_id, pseudo_jeu=pseudo, grade=grade, skin_head_emoji=emoji or None)
        else:
            await add_staff_member(self.server, discord_id, pseudo_jeu=pseudo, grade=grade, skin_head_emoji=emoji)

        for key in selected_keys:
            second_pseudo = second_pseudos.get(key)
            try:
                await grant_statut(self.server, discord_id, key, second_pseudo=second_pseudo or None)
            except NGStatutError as e:
                # Cas rare (course concurrente, statut supprimé entre-temps) —
                # le membre/grade est déjà enregistré, on log et on continue
                # plutôt que de bloquer toute la création pour ça.
                log.warning("[EDIT STAFFLIST] %s : échec attribution statut %s à %s : %s", self.server, key, discord_id, e.message)

        label = GRADE_LABELS.get(grade, grade) if grade else "Sans grade (statut seul)"
        from utils.managers.ng_stafflist_manager import refresh_staff_message
        await refresh_staff_message(interaction.client, self.guild_id, server=self.server)
        members = await list_staff(self.server)
        await interaction.edit_original_response(
            view=EditListView(self.guild_id, self.owner_id, members, server=self.server)
        )
        log.info("[EDIT STAFFLIST] %s : %s (%s) ajouté/mis à jour — %s", self.server, pseudo, discord_id, label)

    async def _after_select_modify(self, interaction: Interaction, user_ids: list[int]) -> None:
        uid = user_ids[0]
        data = await get_staff_member(self.server, uid)
        if data is None:
            member = interaction.guild.get_member(uid)
            name = member.display_name if member else f"<@{uid}>"
            return await interaction.response.edit_message(
                view=_NotFoundView(self.guild_id, self.owner_id, name, server=self.server)
            )
        await interaction.response.edit_message(
            view=_ModifyOptionsView(self.guild_id, self.owner_id, data, server=self.server)
        )

    async def _after_select_remove(self, interaction: Interaction, user_ids: list[int]) -> None:
        uid = user_ids[0]
        data = await get_staff_member(self.server, uid)
        if data is None:
            member = interaction.guild.get_member(uid)
            name = member.display_name if member else f"<@{uid}>"
            return await interaction.response.edit_message(
                view=_NotFoundView(self.guild_id, self.owner_id, name, server=self.server)
            )
        await interaction.response.edit_message(
            view=_ConfirmRemoveView(self.guild_id, self.owner_id, data, server=self.server)
        )


# ════════════════════════════════════════════════════════════
# 🔘 Sous-vue : UserSelect générique
# ════════════════════════════════════════════════════════════

class _UserSelectView(LayoutView):
    def __init__(
        self, guild_id: int, owner_id: int,
        title: str, desc: str,
        on_select,
        *,
        server: str,
    ) -> None:
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self._on_select = on_select
        self.server = server
        self._build(title, desc)

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self, title: str, desc: str) -> None:
        c = system_container("ng")
        c.add_item(TextDisplay(title))
        c.add_item(Separator())
        c.add_item(TextDisplay(desc))

        select = UserSelect(
            placeholder="Sélectionner un membre Discord",
            on_select=self._on_select,
        )
        c.add_item(ActionRow(select))
        c.add_item(Separator())

        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="usel_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# 🔎 Recherche d'un membre EXISTANT (Modifier/Supprimer) — par pseudo,
# jamais via le UserSelect natif de Discord (voir docstring de module).
# ════════════════════════════════════════════════════════════

class _MemberSearchModal(discord.ui.Modal):
    """Recherche un membre déjà présent dans la stafflist, par pseudo_jeu
    (recherche insensible à la casse, sous-chaîne). Ne dépend que de la
    base — fonctionne donc même pour un membre dont le compte Discord a
    été supprimé depuis."""

    def __init__(self, *, guild_id: int, owner_id: int, server: str, title: str, on_results) -> None:
        super().__init__(title=title[:45])
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.server = server
        self._on_results = on_results

        self.query = discord.ui.TextInput(
            label="Pseudo Minecraft (ou une partie)",
            placeholder="Ex : Zion",
            min_length=1, max_length=64, required=True,
        )
        self.add_item(self.query)

    async def on_submit(self, interaction: Interaction) -> None:
        query = self.query.value.strip().lower()
        members = await list_staff(self.server)
        matches = [m for m in members if query in (m["pseudo_jeu"] or "").lower()]
        await self._on_results(interaction, matches, self.query.value.strip())


async def _handle_search_results(
    interaction: Interaction, matches: list[dict], query: str, *,
    guild_id: int, owner_id: int, server: str, title: str, on_pick,
) -> None:
    """Point commun de traitement des résultats d'une _MemberSearchModal
    (recherche initiale ou "Nouvelle recherche" depuis les résultats) :
    UNE seule correspondance → direct sur on_pick (même contrat qu'un
    ancien UserSelect : liste d'un seul discord_id) ; 0 ou plusieurs →
    affiche _MemberSearchResultsView pour choisir/affiner."""
    if len(matches) == 1:
        await on_pick(interaction, [matches[0]["discord_id"]])
        return
    await interaction.response.edit_message(view=_MemberSearchResultsView(
        guild_id, owner_id, server, matches, query, title, on_pick,
    ))


class _MemberSearchResultsView(LayoutView):
    """Résultats d'une recherche _MemberSearchModal. `on_pick` est appelé
    avec `(interaction, [discord_id])` une fois un membre choisi — même
    contrat qu'un ancien UserSelect (liste d'un seul id), pour ne rien
    changer en aval (_after_select_modify/_after_select_remove)."""

    MAX_RESULTS = 25  # limite native d'un discord.ui.Select

    def __init__(
        self, guild_id: int, owner_id: int, server: str,
        matches: list[dict], query: str, title: str, on_pick,
    ) -> None:
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.server = server
        self.matches = matches
        self.query = query
        self.title = title
        self._on_pick = on_pick
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        c = system_container("ng")
        c.add_item(TextDisplay(self.title))
        c.add_item(Separator())

        if not self.matches:
            c.add_item(TextDisplay(f"*Aucun membre de la stafflist ne correspond à « {self.query} ».*"))
        elif len(self.matches) > self.MAX_RESULTS:
            c.add_item(TextDisplay(
                f"**{len(self.matches)} résultats** pour « {self.query} » — trop pour être "
                f"affichés en une fois (max {self.MAX_RESULTS}). Affinez votre recherche."
            ))
        else:
            options = [
                discord.SelectOption(
                    label=(m["pseudo_jeu"] or f"ID {m['discord_id']}")[:100],
                    value=str(m["discord_id"]),
                    description=(GRADE_LABELS.get(m["grade"], m["grade"]) if m["grade"] else "Sans grade")[:100],
                )
                for m in self.matches
            ]
            select = Select(placeholder="Choisir le membre...", options=options)
            select.callback = self._on_select_result
            c.add_item(ActionRow(select))

        c.add_item(Separator())
        btn_retry = Button(label="🔎 Nouvelle recherche", style=ButtonStyle.secondary, custom_id="msr_retry")
        btn_retry.callback = self._on_retry
        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="msr_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_retry, btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _on_select_result(self, interaction: Interaction) -> None:
        discord_id = int(interaction.data["values"][0])
        await self._on_pick(interaction, [discord_id])

    async def _on_retry(self, interaction: Interaction) -> None:
        async def on_results(inter: Interaction, matches: list[dict], query: str) -> None:
            await _handle_search_results(
                inter, matches, query,
                guild_id=self.guild_id, owner_id=self.owner_id, server=self.server,
                title=self.title, on_pick=self._on_pick,
            )

        await interaction.response.send_modal(_MemberSearchModal(
            guild_id=self.guild_id, owner_id=self.owner_id, server=self.server,
            title=self.title, on_results=on_results,
        ))

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# ➕ Sous-vue : Ajout — grade ET statuts en une seule étape
# ════════════════════════════════════════════════════════════

class _AddOptionsView(LayoutView):
    """
    Écran d'ajout unique : grade (boutons) + statuts (multi-select), fusionnés
    en une seule étape (Paul, 2026-08-23, retour utilisateur — auparavant,
    les statuts n'étaient accessibles que via un bouton "🎖️ Statuts" séparé
    du dashboard, obligeant à re-sélectionner le membre une seconde fois).

    Le multi-select accumule une sélection de statuts (`selected_keys`) sans
    rien écrire en base — un clic sur un bouton de grade (y compris
    "🚫 Aucun grade") finalise l'ajout : ouvre le modal pseudo/emoji (+ second
    pseudo par statut concerné) puis crée le membre et attribue les statuts
    choisis en une fois.
    """

    def __init__(
        self, guild_id: int, owner_id: int,
        discord_id: int, member_name: str, statut_defs: list[dict],
        on_finalize,
        *,
        selected_keys: set[str] | None = None,
        error_message: str | None = None,
        server: str,
    ) -> None:
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.discord_id = discord_id
        self.member_name = member_name
        self.statut_defs = statut_defs
        self._on_finalize = on_finalize
        self.selected_keys = set(selected_keys) if selected_keys else set()
        self.error_message = error_message
        self.server = server
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        c = system_container("ng")
        c.add_item(TextDisplay(f"## ➕ Ajouter **{self.member_name}**"))
        if self.error_message:
            c.add_item(TextDisplay(f"⚠️ {self.error_message}"))
        c.add_item(Separator())

        if self.statut_defs:
            lines = [
                f"{'✅' if sd['key'] in self.selected_keys else '⬜'} {sd['emoji'] or '•'} {sd['label']}"
                for sd in self.statut_defs
            ]
            c.add_item(TextDisplay("**Statuts (optionnel, cumulables) :**\n" + "\n".join(lines)))
            c.add_item(Separator())

            options = [
                discord.SelectOption(
                    label=sd["label"], value=sd["key"], emoji=sd["emoji"] or None,
                    default=sd["key"] in self.selected_keys,
                )
                for sd in self.statut_defs
            ][:25]
            select = Select(
                placeholder="Statuts à attribuer...",
                min_values=0, max_values=len(options), options=options,
            )
            select.callback = self._on_select_statuts
            c.add_item(ActionRow(select))
            c.add_item(Separator())

        c.add_item(TextDisplay("**Grade :**"))

        # 6 grades de la hiérarchie, répartis sur 2 rangées de 3.
        row1_grades = GRADES_ORDER[:3]
        row2_grades = GRADES_ORDER[3:]

        row1_buttons = []
        for g in row1_grades:
            b = Button(label=GRADE_LABELS[g], style=ButtonStyle.primary, custom_id=f"addg_{g}")
            b.callback = self._make_callback(g)
            row1_buttons.append(b)

        row2_buttons = []
        for g in row2_grades:
            b = Button(label=GRADE_LABELS[g], style=ButtonStyle.secondary, custom_id=f"addg_{g}")
            b.callback = self._make_callback(g)
            row2_buttons.append(b)

        none_button = Button(label="🚫 Aucun grade (statut seul)", style=ButtonStyle.danger, custom_id="addg_none")
        none_button.callback = self._make_callback(None)

        c.add_item(ActionRow(*row1_buttons))
        c.add_item(ActionRow(*row2_buttons))
        c.add_item(ActionRow(none_button))
        c.add_item(Separator())

        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="addopt_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    def _refresh(self, *, error_message: str | None = None) -> "_AddOptionsView":
        return _AddOptionsView(
            self.guild_id, self.owner_id, self.discord_id, self.member_name, self.statut_defs,
            self._on_finalize, selected_keys=self.selected_keys, error_message=error_message,
            server=self.server,
        )

    async def _on_select_statuts(self, interaction: Interaction) -> None:
        self.selected_keys = set(interaction.data.get("values", []))
        await interaction.response.edit_message(view=self._refresh())

    def _make_callback(self, grade: str | None):
        async def cb(interaction: Interaction) -> None:
            await self._on_grade_chosen(interaction, grade)
        return cb

    async def _on_grade_chosen(self, interaction: Interaction, grade: str | None) -> None:
        if grade is None and not self.selected_keys:
            return await interaction.response.edit_message(view=self._refresh(
                error_message="Choisissez un grade, ou au moins un statut — un ajout "
                              "totalement vide n'a pas de sens."
            ))

        selected_defs = [sd for sd in self.statut_defs if sd["key"] in self.selected_keys]

        if grade is None:
            invisible = [sd for sd in selected_defs if not _has_section(sd)]
            if invisible:
                names = ", ".join(f"**{sd['label']}**" for sd in invisible)
                return await interaction.response.edit_message(view=self._refresh(
                    error_message=f"Sans grade, {names} n'a pas de catégorie dédiée dans "
                                  "`/ngstaff stafflist` (à activer via `/ngstaff config` → "
                                  "Rank/Derank → 🎖️ Statuts) — le membre serait invisible. "
                                  "Choisissez un grade, ou décochez ce(s) statut(s)."
                ))

        # 🔁 Second pseudo demandé UNIQUEMENT si le membre a un grade (staff
        # qui est *aussi* builder, avec un compte dédié différent de son
        # pseudo staff). Sans grade, son pseudo IG habituel (demandé juste
        # après) fait déjà office de pseudo builder — pas de champ en plus
        # à imposer (Paul, 2026-08-23, retour utilisateur ; même règle dans
        # grant_statut, ng_statut_manager.py).
        needing_pseudo = [sd for sd in selected_defs if sd["requires_second_pseudo"]] if grade is not None else []
        if len(needing_pseudo) > 3:
            return await interaction.response.edit_message(view=self._refresh(
                error_message="Trop de statuts à second pseudo sélectionnés à la fois (max 3 "
                              "en une étape) — ajoutez-les un par un via Modifier → Statuts "
                              "une fois le membre créé."
            ))

        selected_keys = set(self.selected_keys)

        async def on_modal_submit(inter: Interaction, pseudo: str, emoji: str, second_pseudos: dict[str, str]) -> None:
            await self._on_finalize(inter, self.discord_id, self.member_name, grade, pseudo, emoji, selected_keys, second_pseudos)

        modal = _AddStaffWithStatutsModal(
            member_name=self.member_name,
            grade_label=GRADE_LABELS.get(grade, grade) if grade else "Sans grade",
            statuts_needing_pseudo=needing_pseudo,
            on_submit=on_modal_submit,
        )
        await interaction.response.send_modal(modal)

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# 📝 Modal d'ajout — pseudo + emoji + second(s) pseudo(s) statut(s)
# ════════════════════════════════════════════════════════════

class _AddStaffWithStatutsModal(discord.ui.Modal):
    """
    Modal dynamique : pseudo + emoji (toujours), + un TextInput second-pseudo
    par statut sélectionné nécessitant `requires_second_pseudo` (borné à 3
    par _AddOptionsView, pour rester sous la limite Discord de 5 composants
    par modal).
    """

    def __init__(
        self, *, member_name: str, grade_label: str, statuts_needing_pseudo: list[dict], on_submit,
    ) -> None:
        super().__init__(title=f"Ajouter — {grade_label}"[:45])
        self._on_submit = on_submit
        self._statut_keys_order = [sd["key"] for sd in statuts_needing_pseudo]

        self.pseudo = discord.ui.TextInput(
            label="Pseudo Minecraft",
            placeholder=f"Ex: {member_name}"[:100],
            min_length=1, max_length=64,
            required=True,
        )
        self.emoji = discord.ui.TextInput(
            label="Emoji skin head (optionnel)",
            placeholder="<:Tete_Pseudo:000000000000000000>",
            min_length=0, max_length=128,
            required=False,
        )
        self.add_item(self.pseudo)
        self.add_item(self.emoji)

        self._pseudo_inputs: dict[str, discord.ui.TextInput] = {}
        for sd in statuts_needing_pseudo:
            field = discord.ui.TextInput(
                label=f"Second pseudo — {sd['label']}"[:45],
                placeholder="Pseudo / compte dédié",
                min_length=1, max_length=64,
                required=True,
            )
            self._pseudo_inputs[sd["key"]] = field
            self.add_item(field)

    async def on_submit(self, interaction: Interaction) -> None:
        second_pseudos = {key: field.value for key, field in self._pseudo_inputs.items()}
        await self._on_submit(interaction, self.pseudo.value, self.emoji.value or "", second_pseudos)


# ════════════════════════════════════════════════════════════
# 🎭 Sous-vue : Sélection de grade (boutons)
# ════════════════════════════════════════════════════════════

class _GradeSelectView(LayoutView):
    def __init__(
        self, guild_id: int, owner_id: int,
        discord_id: int, member_name: str,
        on_grade,
        error_message: str | None = None,
        *,
        server: str,
    ) -> None:
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.discord_id = discord_id
        self.member_name = member_name
        self._on_grade = on_grade
        self.error_message = error_message
        self.server = server
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        c = system_container("ng")
        c.add_item(TextDisplay(f"## Sélectionner un grade\npour **{self.member_name}**"))
        if self.error_message:
            c.add_item(TextDisplay(f"⚠️ {self.error_message}"))
        c.add_item(Separator())

        # 6 grades de la hiérarchie, répartis sur 2 rangées de 3.
        row1_grades = GRADES_ORDER[:3]   # administrateur, super_moderateur, moderateur_plus
        row2_grades = GRADES_ORDER[3:]   # moderateur_confirme, moderateur_test, guide

        row1_buttons = []
        for g in row1_grades:
            b = Button(label=GRADE_LABELS[g], style=ButtonStyle.primary, custom_id=f"grade_{g}")
            b.callback = self._make_callback(g)
            row1_buttons.append(b)

        row2_buttons = []
        for g in row2_grades:
            b = Button(label=GRADE_LABELS[g], style=ButtonStyle.secondary, custom_id=f"grade_{g}")
            b.callback = self._make_callback(g)
            row2_buttons.append(b)

        # Bouton dédié pour retirer le grade (membre "sans grade" — statuts
        # secondaires uniquement). N'a de sens qu'en modification, pas à la
        # création (un nouvel ajout doit avoir un grade pour exister via ce
        # dashboard) — affiché systématiquement, sans effet de bord si déjà
        # sans grade (le callback gère ce cas via update_staff_member).
        none_button = Button(label="🚫 Aucun grade", style=ButtonStyle.danger, custom_id="grade_none")
        none_button.callback = self._make_callback(None)

        c.add_item(ActionRow(*row1_buttons))
        c.add_item(ActionRow(*row2_buttons))
        c.add_item(ActionRow(none_button))
        c.add_item(Separator())

        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="grade_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    def _make_callback(self, grade: str | None):
        async def cb(interaction: Interaction) -> None:
            await self._on_grade(interaction, self.discord_id, self.member_name, grade)
        return cb

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# ✏️ Sous-vue : Options de modification
# ════════════════════════════════════════════════════════════

class _ModifyOptionsView(LayoutView):
    def __init__(
        self, guild_id: int, owner_id: int, member_data: dict, *, server: str
    ) -> None:
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.data = member_data
        self.server = server
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        d = self.data
        label = GRADE_LABELS.get(d["grade"], d["grade"]) if d["grade"] else "*Aucun grade*"
        badges = build_member_badges(d)
        second_pseudo_lines = "".join(
            f"\n• Pseudo {s['label']} : **{s['second_pseudo']}**"
            for s in d.get("statuts", []) if s.get("second_pseudo")
        )

        c = system_container("ng")
        c.add_item(TextDisplay(f"## ✏️ Modifier **{d['pseudo_jeu']}**{badges}"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"• Grade : **{label}**\n"
            f"• Skin : {d['skin_head_emoji'] or '*(vide)*'}\n"
            f"• Discord : <@{d['discord_id']}>"
            f"{second_pseudo_lines}"
        ))
        c.add_item(Separator())

        btn_pseudo   = Button(label="📝 Pseudo",  style=ButtonStyle.primary, custom_id="mod_pseudo")
        btn_grade    = Button(label="🎭 Grade",   style=ButtonStyle.primary, custom_id="mod_grade")
        btn_emoji    = Button(label="🖼️ Emoji",   style=ButtonStyle.primary, custom_id="mod_emoji")
        btn_statuts  = Button(label="🎖️ Statuts", style=ButtonStyle.secondary, custom_id="mod_statuts")
        btn_back     = Button(label="↩️ Retour",  style=ButtonStyle.secondary, custom_id="mod_back")

        btn_pseudo.callback   = self._on_pseudo
        btn_grade.callback    = self._on_grade
        btn_emoji.callback    = self._on_emoji
        btn_statuts.callback  = self._on_statuts
        btn_back.callback     = self._on_back

        c.add_item(ActionRow(btn_pseudo, btn_grade, btn_emoji, btn_statuts, btn_back))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _on_pseudo(self, interaction: Interaction) -> None:
        d = self.data
        modal = TextModal(
            title="Modifier le pseudo",
            label="Nouveau pseudo Minecraft",
            placeholder=d["pseudo_jeu"],
            default=d["pseudo_jeu"],
            min_length=1, max_length=64,
            on_submit=self._save_pseudo,
        )
        await interaction.response.send_modal(modal)

    async def _save_pseudo(self, interaction: Interaction, value: str) -> None:
        # ⏱️ Voir _finalize_add : defer avant tout travail, refresh_staff_message
        # peut désormais dépasser la fenêtre de 3s (pagination multi-messages).
        await interaction.response.defer()
        await update_staff_member(self.server, self.data["discord_id"], pseudo_jeu=value.strip())

        # 🏷️ Le pseudo Discord suit le nouveau pseudo (« Préfixe | pseudo »).
        updated = await get_staff_member(self.server, self.data["discord_id"]) or {
            **self.data, "pseudo_jeu": value.strip(),
        }
        result = await sync_staff_nick(
            interaction.guild, updated, await list_statut_defs(self.server),
            reason=f"Edit stafflist {get_server_display_name(self.server)} : nouveau pseudo",
        )

        from utils.managers.ng_stafflist_manager import refresh_staff_message
        await refresh_staff_message(interaction.client, self.guild_id, server=self.server)
        members = await list_staff(self.server)
        await interaction.edit_original_response(
            view=EditListView(self.guild_id, self.owner_id, members, server=self.server)
        )
        if not result.ok:
            await interaction.followup.send(
                view=warning_container(
                    f"Pseudo **{value.strip()}** enregistré dans la stafflist, mais le renommage Discord "
                    f"en `{result.nick}` est impossible : {result.error}.\n"
                    "-# Le bouton **🔄 Pseudos Discord** permet de réessayer plus tard."
                ),
                ephemeral=True,
            )

    async def _on_grade(self, interaction: Interaction) -> None:
        await interaction.response.edit_message(
            view=_GradeSelectView(
                guild_id=self.guild_id,
                owner_id=self.owner_id,
                discord_id=self.data["discord_id"],
                member_name=self.data["pseudo_jeu"],
                on_grade=self._save_grade,
                server=self.server,
            )
        )

    async def _save_grade(
        self, interaction: Interaction, discord_id: int, member_name: str, grade: str | None
    ) -> None:
        # ⏱️ Voir _finalize_add : defer avant tout travail, refresh_staff_message
        # peut désormais dépasser la fenêtre de 3s (pagination multi-messages).
        await interaction.response.defer()
        await update_staff_member(self.server, discord_id, grade=grade)
        from utils.managers.ng_stafflist_manager import refresh_staff_message
        await refresh_staff_message(interaction.client, self.guild_id, server=self.server)
        members = await list_staff(self.server)
        await interaction.edit_original_response(
            view=EditListView(self.guild_id, self.owner_id, members, server=self.server)
        )

    async def _on_emoji(self, interaction: Interaction) -> None:
        d = self.data
        modal = TextModal(
            title="Modifier l'emoji skin",
            label="Nouvel emoji skin head",
            placeholder="<:Tete_Pseudo:000000000000000000>",
            default=d["skin_head_emoji"],
            min_length=0, max_length=128,
            on_submit=self._save_emoji,
        )
        await interaction.response.send_modal(modal)

    async def _save_emoji(self, interaction: Interaction, value: str) -> None:
        # ⏱️ Voir _finalize_add : defer avant tout travail — c'est précisément
        # ce chemin qui a crashé en prod sur Iris (2026-09-27, "Unknown
        # interaction" 404/10062) : refresh_staff_message dépassait la
        # fenêtre de 3s avant la 1re réponse à l'interaction du modal.
        await interaction.response.defer()
        await update_staff_member(self.server, self.data["discord_id"], skin_head_emoji=value.strip())
        from utils.managers.ng_stafflist_manager import refresh_staff_message
        await refresh_staff_message(interaction.client, self.guild_id, server=self.server)
        members = await list_staff(self.server)
        await interaction.edit_original_response(
            view=EditListView(self.guild_id, self.owner_id, members, server=self.server)
        )

    async def _on_statuts(self, interaction: Interaction) -> None:
        statut_defs = await list_statut_defs(self.server)
        if not statut_defs:
            return await interaction.response.edit_message(
                view=_NoStatutDefinedView(self.guild_id, self.owner_id, server=self.server)
            )
        await interaction.response.edit_message(
            view=_StatutManageView(self.guild_id, self.owner_id, self.data, statut_defs, server=self.server)
        )

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# 🎖️ Sous-vue : Gestion des statuts (grant/revoke, sans effets Discord)
# ════════════════════════════════════════════════════════════

class _StatutManageView(LayoutView):
    """
    Active/désactive les statuts secondaires (builder, com, affilié,
    journaliste...) d'un membre. Contrairement à /ngstaff rank type:statut,
    aucun effet de bord Discord (pas de rôle, pas d'annonce, pas de
    renommage) — pensé pour l'initialisation/correction de roster (Paul,
    2026-08-23).
    """

    def __init__(
        self, guild_id: int, owner_id: int, member_data: dict, statut_defs: list[dict],
        *, server: str, error_message: str | None = None,
    ) -> None:
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.data = member_data
        self.statut_defs = statut_defs
        self.server = server
        self.error_message = error_message
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        d = self.data
        held = {s["key"]: s for s in d.get("statuts", [])}

        c = system_container("ng")
        c.add_item(TextDisplay(f"## 🎖️ Statuts — **{d['pseudo_jeu']}**"))
        if self.error_message:
            c.add_item(TextDisplay(f"⚠️ {self.error_message}"))
        c.add_item(Separator())

        lines = []
        for sd in self.statut_defs:
            emoji = sd["emoji"] or "•"
            if sd["key"] in held:
                extra = f" — *{held[sd['key']]['second_pseudo']}*" if held[sd["key"]].get("second_pseudo") else ""
                lines.append(f"✅ {emoji} **{sd['label']}**{extra}")
            else:
                lines.append(f"⬜ {emoji} {sd['label']}")
        c.add_item(TextDisplay("\n".join(lines)))
        c.add_item(Separator())

        options = [
            discord.SelectOption(
                label=sd["label"],
                value=sd["key"],
                emoji=sd["emoji"] or None,
                description="Retirer ce statut" if sd["key"] in held else "Attribuer ce statut",
            )
            for sd in self.statut_defs
        ][:25]
        select = Select(placeholder="Activer / désactiver un statut...", options=options)
        select.callback = self._on_toggle
        c.add_item(ActionRow(select))
        c.add_item(Separator())

        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="statmg_back")
        btn_back.callback = self._on_back
        c.add_item(ActionRow(btn_back))
        c.add_item(TextDisplay(
            "-# Activation/désactivation directe, sans rôle Discord ni annonce — "
            "utilisez `/ngstaff rank`/`derank` pour ces effets."
        ))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _on_toggle(self, interaction: Interaction) -> None:
        key = interaction.data["values"][0]
        statut_def = next((sd for sd in self.statut_defs if sd["key"] == key), None)
        if statut_def is None:
            return await interaction.response.edit_message(
                view=_StatutManageView(
                    self.guild_id, self.owner_id, self.data, self.statut_defs, server=self.server,
                    error_message="Ce statut a été supprimé entre-temps.",
                )
            )

        held = {s["key"] for s in self.data.get("statuts", [])}

        if key in held:
            # ⏱️ Voir _save_emoji plus haut dans ce fichier : _refresh appelle
            # refresh_staff_message, qui peut désormais dépasser la fenêtre
            # de 3s Discord pour la 1re réponse (pagination multi-messages).
            await interaction.response.defer()
            await revoke_statut(self.server, self.data["discord_id"], key)
            return await self._refresh(interaction)

        # 🚫 Membre sans grade + statut sans catégorie dédiée = invisible dans
        # /ngstaff stafflist (voir _has_section / stafflist_view.py) — bloqué
        # plutôt qu'attribué silencieusement (Paul, 2026-08-23, retour
        # utilisateur).
        if self.data["grade"] is None and not _has_section(statut_def):
            return await interaction.response.edit_message(
                view=_StatutManageView(
                    self.guild_id, self.owner_id, self.data, self.statut_defs, server=self.server,
                    error_message=f"**{statut_def['label']}** n'a pas de catégorie dédiée dans "
                                  "`/ngstaff stafflist` (à activer via `/ngstaff config` → "
                                  "Rank/Derank → 🎖️ Statuts) — sans grade, ce membre serait "
                                  "invisible. Attribuez d'abord un grade, ou activez la "
                                  "catégorie dédiée pour ce statut.",
                )
            )

        # 🔁 Second pseudo demandé UNIQUEMENT si le membre a un grade — sans
        # grade, son pseudo IG habituel fait déjà office de pseudo builder
        # (Paul, 2026-08-23, retour utilisateur ; même règle dans
        # grant_statut, ng_statut_manager.py).
        if statut_def["requires_second_pseudo"] and self.data["grade"] is not None:
            async def on_submit(inter: Interaction, value: str) -> None:
                # ⏱️ Voir _save_emoji plus haut : ce modal débouche sur
                # _refresh (refresh_staff_message), qui peut désormais
                # dépasser la fenêtre de 3s Discord pour la 1re réponse à
                # CETTE interaction (le modal_submit, distincte de celle qui
                # l'a ouvert) — deferred_message_update, invisible pour
                # l'utilisateur.
                await inter.response.defer()
                try:
                    await grant_statut(self.server, self.data["discord_id"], key, second_pseudo=value.strip())
                except NGStatutError as e:
                    fresh_defs = await list_statut_defs(self.server)
                    fresh_data = await get_staff_member(self.server, self.data["discord_id"])
                    return await inter.edit_original_response(
                        view=_StatutManageView(
                            self.guild_id, self.owner_id, fresh_data, fresh_defs,
                            server=self.server, error_message=e.message,
                        )
                    )
                await self._refresh(inter)

            modal = TextModal(
                title=f"Second pseudo — {statut_def['label']}"[:45],
                label="Pseudo / compte secondaire",
                min_length=1, max_length=64,
                on_submit=on_submit,
            )
            return await interaction.response.send_modal(modal)

        # ⏱️ Voir _save_emoji plus haut : ce chemin débouche sur _refresh
        # (refresh_staff_message), qui peut désormais dépasser la fenêtre de
        # 3s Discord pour la 1re réponse à l'interaction.
        await interaction.response.defer()
        try:
            await grant_statut(self.server, self.data["discord_id"], key)
        except NGStatutError as e:
            return await interaction.edit_original_response(
                view=_StatutManageView(
                    self.guild_id, self.owner_id, self.data, self.statut_defs,
                    server=self.server, error_message=e.message,
                )
            )
        await self._refresh(interaction)

    async def _refresh(self, interaction: Interaction) -> None:
        """Toujours appelée sur une interaction déjà deferred par l'appelant
        (voir chaque site d'appel ci-dessus) — jamais un edit_message direct
        ici, refresh_staff_message est trop lent depuis la pagination pour
        rester sous la fenêtre de 3s de la 1re réponse."""
        from utils.managers.ng_stafflist_manager import refresh_staff_message
        await refresh_staff_message(interaction.client, self.guild_id, server=self.server)
        data = await get_staff_member(self.server, self.data["discord_id"])
        statut_defs = await list_statut_defs(self.server)
        await interaction.edit_original_response(
            view=_StatutManageView(self.guild_id, self.owner_id, data, statut_defs, server=self.server)
        )

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# ⚠️ Sous-vue : Aucun statut configuré pour ce serveur
# ════════════════════════════════════════════════════════════

class _NoStatutDefinedView(LayoutView):
    def __init__(self, guild_id: int, owner_id: int, *, server: str) -> None:
        super().__init__(timeout=60)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.server = server
        c = system_container("ng")
        c.add_item(TextDisplay("## 🎖️ Aucun statut configuré"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"Aucun statut (builder, com, affilié, journaliste...) n'est configuré pour "
            f"{get_server_display_name(server)}.\n"
            "Configurez-en via `/ngstaff config` → Rank/Derank → 🎖️ Statuts avant de pouvoir "
            "en attribuer ici."
        ))
        c.add_item(Separator())
        btn = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="nostatut_back")
        btn.callback = self._on_back
        c.add_item(ActionRow(btn))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# 🔄 Sous-vue : Pseudos Discord oubliés
# ════════════════════════════════════════════════════════════

_NICK_LIST_MAX = 20  # lignes affichées par liste (limite de 4000 caractères par message)


def _code(text: str | None) -> str:
    return f"`{(text or '').replace('`', '')}`" if text else "*(aucun)*"


def _lines_with_more(lines: list[str]) -> str:
    shown = lines[:_NICK_LIST_MAX]
    if len(lines) > _NICK_LIST_MAX:
        shown.append(f"-# … et {len(lines) - _NICK_LIST_MAX} autre(s)")
    return "\n".join(shown)


class _NickSyncView(LayoutView):
    """Liste les staffs dont le pseudo Discord ne suit pas la stafflist, et
    propose de tous les renommer d'un coup."""

    def __init__(self, guild_id: int, owner_id: int, *, server: str, mismatches: list, absent: list[dict]) -> None:
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.server = server
        self.mismatches = mismatches
        self.absent = absent
        self._build()

    @classmethod
    async def create(cls, guild: discord.Guild, guild_id: int, owner_id: int, *, server: str) -> "_NickSyncView":
        members = await list_staff(server)
        mismatches, absent = await find_nick_mismatches(guild, members, await list_statut_defs(server))
        return cls(guild_id, owner_id, server=server, mismatches=mismatches, absent=absent)

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        fixable = [m for m in self.mismatches if not m.blocker]
        blocked = [m for m in self.mismatches if m.blocker]

        c = system_container("ng")
        c.add_item(TextDisplay("## 🔄 Pseudos Discord"))
        c.add_item(Separator())

        if not self.mismatches:
            c.add_item(TextDisplay("✅ Tous les staffs présents sur le serveur ont le bon pseudo Discord."))
        if fixable:
            c.add_item(TextDisplay(
                f"**{len(fixable)} pseudo(s) à mettre à jour :**\n"
                + _lines_with_more([f"• <@{m.data['discord_id']}> : {_code(m.current)} → {_code(m.expected)}"
                                    for m in fixable])
            ))
        if blocked:
            c.add_item(TextDisplay(
                f"**{len(blocked)} impossible(s) à renommer par le bot :**\n"
                + _lines_with_more([f"• <@{m.data['discord_id']}> → {_code(m.expected)} — {m.blocker}"
                                    for m in blocked])
            ))
        if self.absent:
            c.add_item(TextDisplay(
                f"-# {len(self.absent)} membre(s) de la stafflist ne sont plus sur le serveur : "
                + ", ".join(f"**{a['pseudo_jeu']}**" for a in self.absent[:_NICK_LIST_MAX])
                + (" …" if len(self.absent) > _NICK_LIST_MAX else "")
            ))
        c.add_item(Separator())

        buttons = []
        if fixable:
            btn_go = Button(label=f"✅ Renommer ({len(fixable)})", style=ButtonStyle.success, custom_id="ns_go")
            btn_go.callback = self._on_apply
            buttons.append(btn_go)
        btn_back = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="ns_back")
        btn_back.callback = self._on_back
        buttons.append(btn_back)
        c.add_item(ActionRow(*buttons))
        c.add_item(TextDisplay("-# GuideOn Studio — format : Préfixe | pseudo (comme /ngstaff rank)"))
        self.add_item(c)

    async def _on_apply(self, interaction: Interaction) -> None:
        await interaction.response.defer()
        reason = f"Synchro pseudos stafflist {get_server_display_name(self.server)}"
        done, failed = 0, []
        for m in self.mismatches:
            if m.blocker:
                continue
            result = await rename_staff_member(m.member, m.expected, reason=reason)
            if result.ok:
                done += 1
            else:
                failed.append(f"• <@{m.data['discord_id']}> → {_code(m.expected)} — {result.error}")
        log.info("[EDIT STAFFLIST] %s : synchro pseudos — %d renommé(s), %d échec(s)", self.server, done, len(failed))

        # Écran rafraîchi (il ne reste que les cas bloqués / en échec).
        await interaction.edit_original_response(
            view=await _NickSyncView.create(interaction.guild, self.guild_id, self.owner_id, server=self.server)
        )
        msg = f"**{done}** pseudo(s) Discord mis à jour."
        if failed:
            msg += f"\n\n**{len(failed)} échec(s) :**\n" + _lines_with_more(failed)
        await interaction.followup.send(
            view=(warning_container(msg) if failed else success_container(msg)), ephemeral=True,
        )

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# ✅ Sous-vue : Confirmation suppression
# ════════════════════════════════════════════════════════════

class _ConfirmRemoveView(LayoutView):
    def __init__(
        self, guild_id: int, owner_id: int, member_data: dict, *, server: str
    ) -> None:
        super().__init__(timeout=60)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.data = member_data
        self.server = server
        self._build()

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _build(self) -> None:
        d = self.data
        label = GRADE_LABELS.get(d["grade"], d["grade"]) if d["grade"] else "*Aucun grade*"
        badges = build_member_badges(d)
        statuts = d.get("statuts", [])
        statuts_line = (
            ", ".join(f"{s.get('emoji') or ''} {s['label']}".strip() for s in statuts)
            if statuts else "*aucun*"
        )
        c = system_container("ng")
        c.add_item(TextDisplay("## ⚠️ Confirmer la suppression"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"Retirer **{d['pseudo_jeu']}**{badges} (<@{d['discord_id']}>) de la liste staff ?\n"
            f"Grade : **{label}**\n"
            f"Statuts : {statuts_line}\n\n"
            f"*Aucun message ni rôle Discord ne sera modifié — les statuts ci-dessus seront "
            f"également retirés.*"
        ))
        c.add_item(Separator())

        btn_confirm = Button(label="✅ Confirmer", style=ButtonStyle.danger, custom_id="cr_confirm")
        btn_cancel  = Button(label="↩️ Annuler",  style=ButtonStyle.secondary, custom_id="cr_cancel")
        btn_confirm.callback = self._on_confirm
        btn_cancel.callback  = self._on_cancel
        c.add_item(ActionRow(btn_confirm, btn_cancel))
        c.add_item(TextDisplay("-# GuideOn Studio"))
        self.add_item(c)

    async def _on_confirm(self, interaction: Interaction) -> None:
        # ⏱️ Voir _save_emoji (edit_list_view.py, plus haut) : defer avant
        # tout travail — refresh_staff_message peut désormais dépasser la
        # fenêtre de 3s Discord pour la 1re réponse (pagination
        # multi-messages).
        await interaction.response.defer()
        await remove_staff_member(self.server, self.data["discord_id"])
        # 🧹 NGStaffStatut n'a pas de FK vers ng_staff (seulement vers
        # ng_statut_defs, cascade sur suppression de statut) — sans cet
        # appel, les attributions restaient orphelines en base après une
        # suppression de membre (Paul, 2026-08-23).
        await revoke_all_statuts(self.server, self.data["discord_id"])
        from utils.managers.ng_stafflist_manager import refresh_staff_message
        await refresh_staff_message(interaction.client, self.guild_id, server=self.server)
        members = await list_staff(self.server)
        await interaction.edit_original_response(
            view=EditListView(self.guild_id, self.owner_id, members, server=self.server)
        )

    async def _on_cancel(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)


# ════════════════════════════════════════════════════════════
# ❌ Sous-vue : Membre introuvable
# ════════════════════════════════════════════════════════════

class _NotFoundView(LayoutView):
    def __init__(
        self, guild_id: int, owner_id: int, member_name: str, *, server: str
    ) -> None:
        super().__init__(timeout=60)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.server = server
        c = system_container("ng")
        c.add_item(TextDisplay("## ❌ Membre introuvable"))
        c.add_item(Separator())
        c.add_item(TextDisplay(
            f"**{member_name}** n'est pas dans la liste du staff {get_server_display_name(server)}."
        ))
        c.add_item(Separator())
        btn = Button(label="↩️ Retour", style=ButtonStyle.secondary, custom_id="nf_back")
        btn.callback = self._on_back
        c.add_item(ActionRow(btn))
        self.add_item(c)

    async def interaction_check(self, interaction: Interaction) -> bool:
        return interaction.user.id == self.owner_id

    async def _on_back(self, interaction: Interaction) -> None:
        await _back_to_main(interaction, self.owner_id, self.server)