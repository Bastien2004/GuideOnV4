"""
scripts/fix_autorole_missing.py — Donne les rôles automatiques aux membres qui
ne les ont jamais reçus (réparation one-shot, à lancer UNE FOIS après le
déploiement du rattrapage automatique de l'auto-rôle).

Contexte :
    Avant ce correctif, un membre arrivé pendant une coupure du bot ne
    recevait jamais ses rôles automatiques, et un seul rôle invalide (ex.
    rôle Booster) empêchait d'attribuer les suivants. Le bot rattrape
    désormais les arrivées pendant une coupure (cf. autorole_checked_at),
    mais pas les oublis passés : c'est le rôle de ce script.

Qui est concerné :
    Les membres (hors bots) arrivés DEPUIS la date de référence qui n'ont pas
    TOUS les rôles automatiques attribuables du serveur. Date de référence :
    --depuis AAAA-MM-JJ, sinon la date de création de la config auto-rôle du
    serveur. Mêmes règles que le bot : rôles supprimés, gérés, au-dessus du
    bot ou porteurs de permissions sensibles ignorés ; 3e rôle seulement si
    le serveur est Gold+.

⚠️ Attention aux rôles qu'on RETIRE volontairement après l'arrivée (ex. un
   rôle « Non vérifié » enlevé après vérification) : ce script les
   redonnerait. D'où le DRY-RUN par défaut, et les options --role (ne
   traiter que certains rôles) et --depuis (ne traiter que les arrivées
   récentes).

Sécurité :
    - DRY-RUN par défaut : affiche, serveur par serveur, combien de membres
      recevraient quels rôles (avec quelques exemples), sans rien modifier.
    - Modification réelle seulement avec --apply.
    - Idempotent : un membre qui a déjà ses rôles n'est pas touché.
    - Peut être lancé bot allumé (connexion Discord séparée, mêmes
      identifiants) ; une requête par membre, espacée de 0,5 s.

Usage :
    python -m scripts.fix_autorole_missing                         # dry-run, tous les serveurs
    python -m scripts.fix_autorole_missing --guild 123456789       # un seul serveur
    python -m scripts.fix_autorole_missing --depuis 2026-11-01     # arrivées depuis le 1er novembre
    python -m scripts.fix_autorole_missing --role 111 --role 222   # seulement ces rôles
    python -m scripts.fix_autorole_missing --apply                 # applique réellement
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

import discord

from utils.autorole_logic import configured_roles
from utils.logging_config import setup_logging
from utils.managers.autorole_manager import all_active_configs, config_created_at, touch_checked
from utils.settings import settings

log = logging.getLogger(__name__)

PAUSE_SECONDS = 0.5
EXAMPLES = 5


def _parse_date(value: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise argparse.ArgumentTypeError("format attendu : AAAA-MM-JJ (ex : 2026-11-01)")


async def plan_guild(guild: discord.Guild, cfg: dict, *, since: Optional[datetime],
                     only_roles: set[int]) -> tuple[list[tuple[discord.Member, list[discord.Role]]], dict]:
    """[(membre, rôles manquants)] pour ce serveur, et les emplacements ignorés."""
    roles, skipped = configured_roles(guild, cfg)
    if only_roles:
        roles = [r for r in roles if r.id in only_roles]
    if since is None:
        since = await config_created_at(guild.id)
    plan = []
    for member in guild.members:
        if member.bot or member.joined_at is None:
            continue
        if since is not None and member.joined_at < since:
            continue
        missing = [r for r in roles if r not in member.roles]
        if missing:
            plan.append((member, missing))
    return plan, skipped


async def run(*, apply: bool, guild_id: Optional[int], since: Optional[datetime], only_roles: set[int]) -> None:
    configs = {c["guild_id"]: c for c in await all_active_configs()}
    if guild_id is not None:
        configs = {k: v for k, v in configs.items() if k == guild_id}
    if not configs:
        print("Aucun serveur avec l'auto-rôle actif à traiter.")
        return

    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True
    client = discord.Client(intents=intents, chunk_guilds_at_startup=True)
    done = asyncio.Event()

    @client.event
    async def on_ready():
        try:
            total_members = total_roles = 0
            treated: list[int] = []
            for gid, cfg in configs.items():
                guild = client.get_guild(gid)
                if guild is None:
                    print(f"\n[{gid}] serveur inaccessible (bot retiré ?) : ignoré")
                    continue
                if not guild.chunked:
                    await guild.chunk()
                plan, skipped = await plan_guild(guild, cfg, since=since, only_roles=only_roles)
                print(f"\n[{gid}] {guild.name} : {len(plan)} membre(s) à compléter")
                for key, why in skipped.items():
                    print(f"   - {key} ignoré : {why.splitlines()[0]}")
                per_role: dict[str, int] = {}
                for _, missing in plan:
                    for r in missing:
                        per_role[r.name] = per_role.get(r.name, 0) + 1
                for name, n in per_role.items():
                    print(f"   - @{name} : {n} membre(s)")
                for member, missing in plan[:EXAMPLES]:
                    print(f"     ex. {member} (arrivé le {member.joined_at:%d/%m/%Y}) ← {', '.join('@' + r.name for r in missing)}")
                if not apply:
                    continue
                for member, missing in plan:
                    try:
                        await member.add_roles(*missing, reason="AutoRôle — réparation des oublis (script)", atomic=False)
                        total_members += 1
                        total_roles += len(missing)
                    except discord.HTTPException as exc:
                        print(f"     ⚠️ {member} : échec ({exc.status})")
                    await asyncio.sleep(PAUSE_SECONDS)
                treated.append(gid)
            if apply:
                await touch_checked(treated)
                print(f"\n✅ Terminé : {total_roles} rôle(s) donnés à {total_members} membre(s).")
            else:
                print("\nDRY-RUN : rien n'a été modifié. Relance avec --apply pour appliquer.")
        finally:
            done.set()

    async with client:
        start = asyncio.create_task(client.start(settings.discord_token))
        await done.wait()
        await client.close()
        try:
            await start
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Donne les rôles automatiques manquants (réparation one-shot).")
    parser.add_argument("--apply", action="store_true", help="Applique réellement (sinon : dry-run)")
    parser.add_argument("--guild", type=int, default=None, help="ID d'un seul serveur à traiter")
    parser.add_argument("--depuis", type=_parse_date, default=None,
                        help="Seulement les membres arrivés depuis cette date (AAAA-MM-JJ). "
                             "Par défaut : date de création de la config auto-rôle.")
    parser.add_argument("--role", type=int, action="append", default=[], help="Ne traiter que ce rôle (répétable)")
    args = parser.parse_args()
    setup_logging()
    asyncio.run(run(apply=args.apply, guild_id=args.guild, since=args.depuis, only_roles=set(args.role)))


if __name__ == "__main__":
    main()
