"""
scripts/check_boutique.py — Vérifie l'installation de la boutique. LECTURE SEULE : ne modifie rien.

    python -m scripts.check_boutique
"""
import asyncio
import sys

from sqlalchemy import func, inspect, select

from utils.db.engine import engine
from utils.db.models.boutique import ShopEntry, ShopSubscription
from utils.db.models.control_admin import CommandControl
from utils.db.session import get_session
from utils.settings import settings

problems = 0


def line(ok: bool | None, text: str) -> None:
    """ok None : à savoir, pas une erreur."""
    global problems
    problems += ok is False
    print({True: "✅", False: "❌", None: "ℹ️ "}[ok], text)


async def main() -> None:
    async with engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    migrated = {"shop_subscriptions", "shop_events"} <= tables
    line(migrated, "Migration boutique appliquée" if migrated
         else "Migration manquante → lance : alembic upgrade head")

    if migrated:
        async with get_session() as session:
            entries = set((await session.execute(select(ShopEntry.role, ShopEntry.discord_id))).all())
            active = set((await session.execute(
                select(ShopSubscription.role, ShopSubscription.discord_id)
                .where(ShopSubscription.ended_at.is_(None)).distinct())).all())
            sources = (await session.execute(
                select(ShopSubscription.source, func.count())
                .where(ShopSubscription.ended_at.is_(None)).group_by(ShopSubscription.source))).all()
        line(entries == active, f"{len(entries)} accès, tous avec une origine" if entries == active else
             f"Écart : {len(entries - active)} accès sans origine, {len(active - entries)} origine(s) sans accès")
        for source, n in sources:
            line(None, f"{n} accès « {source} »")

    if "command_controls" in tables:
        async with get_session() as session:
            known = set((await session.scalars(select(CommandControl.command_name).where(
                CommandControl.command_name.in_(("boutique_cmd", "dev_boutique"))))).all())
        line(len(known) == 2, "Commandes connues de /dev maintenance" if len(known) == 2
             else "Commandes non enregistrées → lance : python -m scripts.seed_command_controls")

    line(len(settings.api_token or "") >= 32, "API_TOKEN défini" if len(settings.api_token or "") >= 32
         else "API_TOKEN absent ou trop court (32 caractères minimum) : le site ne peut rien envoyer au bot")
    line(None, f"Bouton « boutique » → {settings.shop_url}")
    line(None, "Gold+ inclus dans le VIP : attribués " + ("dans /boutique (bot)" if settings.vip_slots_in_bot else "sur le site"))
    line(None, f"Salon d'équipe : {settings.shop_log_channel_id}" if settings.shop_log_channel_id
         else "Salon d'équipe non réglé (SHOP_LOG_CHANNEL_ID)")
    print("\nTout est bon." if not problems else f"\n{problems} point(s) à corriger.")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    asyncio.run(main())
