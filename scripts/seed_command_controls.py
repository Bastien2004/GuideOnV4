"""
scripts/seed_command_controls.py — Remplit la table de maintenance (command_controls, /dev).

COMMANDS = toutes les commandes du bot qui passent par verifier_commande()
(123 au 05/12/2026, même liste que utils/command_debug.py). À tenir à jour
quand une commande est ajoutée ou supprimée.

Usage (depuis la racine du dépôt) :
    python -m scripts.seed_command_controls            # ajoute les commandes manquantes (rien d'autre ne change)
    python -m scripts.seed_command_controls --prune    # + supprime les lignes des commandes qui n'existent plus
    python -m scripts.seed_command_controls --reset    # VIDE la table puis la remplit (états de maintenance perdus)

Les commandes déjà présentes gardent leur état (activée / en maintenance),
sauf avec --reset. Avec --reset, tout est activé sauf DISABLED.
Le bot relit la table dans la minute (cache de command_toggle_manager).
"""

import argparse
import asyncio

from sqlalchemy import delete, func, select

from utils.db.models.control_admin import CommandControl
from utils.db.session import get_session

COMMANDS = [
    # ── Général (7) ──
    "id_cmd",
    "info_cmd",
    "ping_cmd",
    "report_cmd",
    "timestamp_cmd",
    "user_cmd",
    "wiki_cmd",

    # ── Alpha (7) ──
    "alpha_event_list",
    "alpha_event_regle",
    "alpha_event_start",
    "alpha_index",
    "alpha_nous_rejoindre",
    "alpha_regle_interne",
    "alpha_test",

    # ── Anniversaires (4) ──
    "birthday_add",
    "birthday_config",
    "birthday_list",
    "birthday_next",

    # ── Config (7) ──
    "config_auto_fil",
    "config_autorole",
    "config_bienvenue",
    "config_join_to_create",
    "config_logs",
    "config_role_all",
    "config_role_reaction",

    # ── Delta (1) ──
    "delta_test",

    # ── Dev (17) ──
    "dev_avatar_bot",
    "dev_botban",
    "dev_command_visibility",
    "dev_database",
    "dev_debug_cmd",
    "dev_delete_message",
    "dev_gold",
    "dev_guild_info",
    "dev_health",
    "dev_join_serv",
    "dev_kick",
    "dev_maintenance",
    "dev_permissions",
    "dev_setngversion",
    "dev_stat_cmd",
    "dev_stat_server",
    "dev_vip",

    # ── Économie (13) ──
    "eco_articles",
    "eco_balance",
    "eco_config",
    "eco_config_shop",
    "eco_daily",
    "eco_drop",
    "eco_gestion",
    "eco_inv_admin",
    "eco_inventaire",
    "eco_leaderboard",
    "eco_pay",
    "eco_shop",
    "eco_top",

    # ── Expérience (5) ──
    "exp_config",
    "exp_gestion",
    "exp_info",
    "exp_leaderboard",
    "exp_level",

    # ── Giveaway (4) ──
    "giveaway_blacklist",
    "giveaway_create",
    "giveaway_list",
    "giveaway_manage",

    # ── Invitations (4) ──
    "invite_classement",
    "invite_config",
    "invite_gestion",
    "invite_user",

    # ── Iris (2) ──
    "iris_reglement",
    "iris_test",

    # ── Medialink (1) ──
    "medialink_config",

    # ── Modération (18) ──
    "mod_ban",
    "mod_clear",
    "mod_config",
    "mod_historique",
    "mod_kick",
    "mod_lock",
    "mod_mute",
    "mod_permissions",
    "mod_piege",
    "mod_purge",
    "mod_rename",
    "mod_softban",
    "mod_tempban",
    "mod_unban",
    "mod_unlock",
    "mod_unmute",
    "mod_voice_manage",
    "mod_warn",

    # ── NationsGlory (9) ──
    "ng_autel",
    "ng_convert",
    "ng_dynmaps",
    "ng_info",
    "ng_onu",
    "ng_rd",
    "ng_sanction",
    "ng_skin",
    "ng_version",

    # ── NG Staff (6) ──
    "ngstaff_config",
    "ngstaff_derank",
    "ngstaff_edit_stafflist",
    "ngstaff_nota_debug",
    "ngstaff_rank",
    "ngstaff_stafflist",

    # ── QR codes (3) ──
    "qr_generate",
    "qr_list",
    "qr_scan",

    # ── Rappels (3) ──
    "rappel_create",
    "rappel_delete",
    "rappel_list",

    # ── Tickets (12) ──
    "ticket_add",
    "ticket_ban",
    "ticket_close",
    "ticket_delete",
    "ticket_panel_create",
    "ticket_panel_delete",
    "ticket_panel_edit",
    "ticket_panel_list",
    "ticket_remove",
    "ticket_rename",
    "ticket_unban",
    "ticket_wakeup",
]

# Commandes à créer EN MAINTENANCE (désactivées) lors d'un ajout ou d'un --reset.
DISABLED: set[str] = set()


def _insert_missing(session, names: list[str]):
    """INSERT ... ON CONFLICT DO NOTHING (PostgreSQL en prod, SQLite en test)."""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(CommandControl).values([{"command_name": n, "enabled": n not in DISABLED} for n in names])
    return stmt.on_conflict_do_nothing(index_elements=["command_name"])


async def seed(*, prune: bool = False, reset: bool = False) -> dict:
    assert len(COMMANDS) == len(set(COMMANDS)), "doublon dans COMMANDS"
    unknown = DISABLED - set(COMMANDS)
    assert not unknown, f"DISABLED contient des commandes inconnues : {sorted(unknown)}"
    deleted = 0
    async with get_session() as session:
        if reset:
            deleted = (await session.execute(delete(CommandControl))).rowcount or 0
        elif prune:
            deleted = (await session.execute(
                delete(CommandControl).where(CommandControl.command_name.not_in(COMMANDS))
            )).rowcount or 0
        inserted = (await session.execute(_insert_missing(session, COMMANDS))).rowcount or 0
        total = (await session.execute(select(func.count()).select_from(CommandControl))).scalar_one()
    return {"deleted": deleted, "inserted": inserted, "total": total}


def main() -> None:
    parser = argparse.ArgumentParser(description="Remplit la table de maintenance des commandes (/dev).")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prune", action="store_true", help="Supprime aussi les commandes qui n'existent plus")
    group.add_argument("--reset", action="store_true", help="Vide la table avant de la remplir (états perdus)")
    args = parser.parse_args()
    result = asyncio.run(seed(prune=args.prune, reset=args.reset))
    if args.reset:
        print(f"🗑️ Table vidée : {result['deleted']} ligne(s) supprimée(s).")
    elif args.prune:
        print(f"🗑️ {result['deleted']} commande(s) obsolète(s) supprimée(s).")
    print(f"✅ {result['inserted']} commande(s) ajoutée(s) · {result['total']} dans la table "
          f"({len(COMMANDS)} référencées).")


if __name__ == "__main__":
    main()
