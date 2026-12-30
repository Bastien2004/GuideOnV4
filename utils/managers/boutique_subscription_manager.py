"""
utils/managers/boutique_subscription_manager.py — Abonnements de la boutique GuideOn.

Deux tables :
  - shop_subscriptions : les RAISONS d'un accès (abonnement payé sur le site,
    cadeau de l'équipe, Gold+ inclus dans un VIP, accès d'avant la mise à jour) ;
  - shop_entries : l'ACCÈS lui-même (lu par is_gold / is_vip). Il est recalculé
    ici, dans la même transaction, à chaque changement : présent tant qu'au
    moins une raison est active.

Ce module ne touche que la base. Il renvoie des `Change` ; les effets sur
Discord (MP, salon d'équipe, avatar) sont dans utils/boutique/effects.py.

Fin d'un abonnement « site » :
  - renouvellement arrêté (cancelled_at) → coupé pile à expires_at ;
  - sinon, GRACE de délai après expires_at : un prélèvement PayPal ou un appel
    du site en retard ne coupe pas un client à jour.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import delete, func, or_, select, text

from utils.db.models.boutique import ShopEntry, ShopEvent, ShopRole, ShopSubscription
from utils.db.session import get_session
from utils.managers import boutique_manager as bm
from utils.settings import settings

log = logging.getLogger(__name__)

SOURCE_SITE = "site"
SOURCE_MANUAL = "manuel"
SOURCE_VIP = "vip"
SOURCE_LEGACY = "historique"

# Ce que /dev gold et /dev vip peuvent retirer.
TEAM_SOURCES = (SOURCE_MANUAL, SOURCE_LEGACY)

SOURCE_LABELS = {
    SOURCE_SITE: "Abonnement payé sur le site",
    SOURCE_MANUAL: "Offert par l'équipe GuideOn",
    SOURCE_VIP: "Gold+ inclus dans un VIP",
    SOURCE_LEGACY: "Accès d'avant la mise à jour (origine non connue)",
}

GRACE = timedelta(days=3)
REMINDER_BEFORE = timedelta(days=3)

# Garde-fou de la synchronisation : au-delà, il faut force=True.
SYNC_MAX_CLOSE = 5
SYNC_MAX_CLOSE_RATIO = 0.2


class ShopSubscriptionError(Exception):
    """Refus avec un message prêt à afficher."""

    def __init__(self, message: str, *, code: str = "refus") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(slots=True)
class Change:
    """Un changement en base. gained / lost : l'ACCÈS a vraiment changé."""

    action: str                 # ajout, renouvellement, résiliation, fin
    sub: dict
    gained: bool = False
    lost: bool = False


# ============================================================
# 🔩 Fonctions utilitaires
# ============================================================

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def cutoff(sub: dict) -> Optional[datetime]:
    """Moment où l'accès sera réellement coupé (délai de grâce compris). None = jamais seul."""
    end = sub["expires_at"]
    if end is None:
        return None
    if sub["source"] == SOURCE_SITE and sub["cancelled_at"] is None:
        return end + GRACE
    return end


def renews(sub: dict) -> bool:
    """True si l'abonnement se renouvelle tout seul (payé, non résilié)."""
    return sub["source"] == SOURCE_SITE and sub["cancelled_at"] is None


def _to_dict(row: ShopSubscription) -> dict:
    return {
        "id": row.id,
        "role": row.role,
        "discord_id": row.discord_id,
        "source": row.source,
        "reference": row.reference,
        "payer_id": row.payer_id,
        "expires_at": aware(row.expires_at),
        "cancelled_at": aware(row.cancelled_at),
        "reminded_at": aware(row.reminded_at),
        "ended_at": aware(row.ended_at),
        "end_reason": row.end_reason,
        "granted_by": row.granted_by,
        "note": row.note,
        "created_at": aware(row.created_at),
    }


def _event(session, action: str, row: ShopSubscription, *, actor_id=None, detail: Optional[str] = None) -> None:
    session.add(ShopEvent(
        action=action, role=row.role.value, discord_id=row.discord_id, source=row.source,
        reference=row.reference, payer_id=row.payer_id,
        actor_id=str(actor_id) if actor_id is not None else None,
        detail=(detail or None) and detail[:200],
    ))


async def _lock(session, *keys: str) -> None:
    """Verrou PostgreSQL jusqu'à la fin de la transaction (deux appels du site en même temps).

    Ordre fixe (référence, puis VIP, puis serveurs) : deux transactions ne
    peuvent pas s'attendre l'une l'autre. SQLite (tests) : un seul écrivain, rien à faire.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    def order(key: str) -> tuple[int, str]:
        return (0 if key.startswith("ref:") else 1 if key.startswith("VIP:") else 2, key)

    for key in sorted(set(keys), key=order):
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"boutique:{key}"})


def _target(role: ShopRole, discord_id: str) -> str:
    return f"{role.value}:{discord_id}"


async def _refresh_access(session, role: ShopRole, discord_id: str) -> tuple[bool, bool]:
    """Aligne shop_entries sur les raisons actives. Renvoie (accès gagné, accès perdu)."""
    await session.flush()
    active = await session.scalar(select(func.count()).select_from(ShopSubscription).where(
        ShopSubscription.role == role,
        ShopSubscription.discord_id == discord_id,
        ShopSubscription.ended_at.is_(None),
    ))
    entry = await session.scalar(select(ShopEntry).where(
        ShopEntry.role == role, ShopEntry.discord_id == discord_id,
    ))
    if active and entry is None:
        session.add(ShopEntry(role=role, discord_id=discord_id))
        await session.flush()
        return True, False
    if not active and entry is not None:
        await session.delete(entry)
        await session.flush()
        return False, True
    return False, False


async def _close_rows(session, rows: Iterable[ShopSubscription], reason: str, *, actor_id=None) -> list[Change]:
    """Termine des abonnements. Un VIP qui perd son accès libère aussi ses Gold+ inclus."""
    changes: list[Change] = []
    for row in rows:
        if row.ended_at is not None:
            continue
        row.ended_at = utcnow()
        row.end_reason = reason[:64]
        _event(session, "fin", row, actor_id=actor_id, detail=reason)
        gained, lost = await _refresh_access(session, row.role, row.discord_id)
        changes.append(Change("fin", _to_dict(row), gained=gained, lost=lost))
        if row.role is ShopRole.VIP and lost:
            slots = (await session.scalars(select(ShopSubscription).where(
                ShopSubscription.source == SOURCE_VIP,
                ShopSubscription.payer_id == row.discord_id,
                ShopSubscription.ended_at.is_(None),
            ).order_by(ShopSubscription.discord_id))).all()
            if slots:
                await _lock(session, *(_target(s.role, s.discord_id) for s in slots))
                changes += await _close_rows(session, slots, "VIP terminé", actor_id=actor_id)
    return changes


async def _find(session, reference: str) -> Optional[ShopSubscription]:
    return await session.scalar(select(ShopSubscription).where(ShopSubscription.reference == reference))


# ============================================================
# ➕ Ouvrir / renouveler
# ============================================================

async def _open(session, role: ShopRole, discord_id: str, source: str, *, reference: Optional[str],
                payer_id: Optional[str], expires_at: Optional[datetime], cancelled: bool,
                actor_id, note: Optional[str]) -> list[Change]:
    now = utcnow()
    changes: list[Change] = []
    if reference:
        row = await _find(session, reference)
        if row is not None and (row.role is not role or row.discord_id != discord_id):
            # Même abonnement déplacé vers un autre serveur : l'ancien perd cette raison.
            await _lock(session, _target(row.role, row.discord_id))
            old_role, old_id = row.role, row.discord_id
            _event(session, "fin", row, actor_id=actor_id, detail=f"Déplacé vers {discord_id}")
            row.role, row.discord_id = role, discord_id
            _, lost = await _refresh_access(session, old_role, old_id)
            changes.append(Change("fin", {**_to_dict(row), "role": old_role, "discord_id": old_id,
                                          "end_reason": "Déplacé vers un autre bénéficiaire"}, lost=lost))
    else:
        row = await session.scalar(select(ShopSubscription).where(
            ShopSubscription.role == role, ShopSubscription.discord_id == discord_id,
            ShopSubscription.source == source, ShopSubscription.reference.is_(None),
            ShopSubscription.ended_at.is_(None),
        ).order_by(ShopSubscription.id).limit(1))

    if row is None:
        row = ShopSubscription(role=role, discord_id=discord_id, source=source, reference=reference)
        session.add(row)
        action = "ajout"
    else:
        action = "ajout" if row.ended_at is not None else "renouvellement"
        row.ended_at, row.end_reason = None, None
        if expires_at != aware(row.expires_at):
            row.reminded_at = None

    # expires_at / payer absents d'un appel = « pas d'information », jamais « effacer ».
    if expires_at is not None or action == "ajout":
        row.expires_at = expires_at
    if payer_id:
        row.payer_id = payer_id
    if note:
        row.note = note[:200]
    if actor_id is not None:
        row.granted_by = str(actor_id)
    was_cancelled = row.cancelled_at is not None
    row.cancelled_at = (row.cancelled_at or now) if cancelled else None
    if action == "renouvellement" and cancelled and not was_cancelled:
        action = "résiliation"

    await session.flush()
    end = aware(row.expires_at)
    _event(session, action, row, actor_id=actor_id,
           detail=f"Jusqu'au {end:%d/%m/%Y %H:%M} UTC" if end else "Sans date de fin")
    gained, lost = await _refresh_access(session, role, discord_id)

    # Un abonnement payé identifié remplace les lignes sans référence du même
    # bénéficiaire (ancien appel du site, reprise de l'existant). Sinon l'accès
    # resterait ouvert pour toujours après la résiliation.
    if reference and source == SOURCE_SITE:
        old = (await session.scalars(select(ShopSubscription).where(
            ShopSubscription.role == role, ShopSubscription.discord_id == discord_id,
            ShopSubscription.source.in_((SOURCE_LEGACY, SOURCE_SITE)),
            ShopSubscription.reference.is_(None), ShopSubscription.ended_at.is_(None),
        ))).all()
        await _close_rows(session, old, "Rattaché à un abonnement du site", actor_id=actor_id)

    changes.append(Change(action, _to_dict(row), gained=gained, lost=lost))
    return changes


async def open_subscription(
    role: ShopRole, discord_id: int | str, source: str, *, reference: Optional[str] = None,
    payer_id: int | str | None = None, expires_at: Optional[datetime] = None,
    cancelled: bool = False, actor_id: int | str | None = None, note: Optional[str] = None,
) -> list[Change]:
    """Crée, renouvelle ou réactive un abonnement. Rejouable sans risque (même référence = même ligne)."""
    discord_id = str(discord_id)
    expires_at = aware(expires_at)
    if source == SOURCE_VIP:
        raise ShopSubscriptionError("Utilise assign_slot() pour un Gold+ inclus dans un VIP.")
    async with get_session() as session:
        keys = [_target(role, discord_id)]
        if reference:
            keys.append(f"ref:{reference}")
        await _lock(session, *keys)
        changes = await _open(
            session, role, discord_id, source, reference=reference,
            payer_id=str(payer_id) if payer_id is not None else None,
            expires_at=expires_at, cancelled=cancelled, actor_id=actor_id, note=note,
        )
    await _after(changes)
    return changes


# ============================================================
# ➖ Résilier / terminer
# ============================================================

async def cancel_renewal(reference: str, *, ends_at: Optional[datetime] = None, actor_id=None) -> list[Change]:
    """Renouvellement arrêté : l'accès reste jusqu'à la fin de la période payée."""
    async with get_session() as session:
        await _lock(session, f"ref:{reference}")
        row = await _find(session, reference)
        if row is None:
            raise ShopSubscriptionError(f"Abonnement introuvable : {reference}", code="introuvable")
        if row.ended_at is not None:
            return []
        if ends_at is not None:
            row.expires_at = aware(ends_at)
            row.reminded_at = None
        if row.expires_at is None:
            raise ShopSubscriptionError(
                "Date de fin inconnue : envoyez expires_at avec la résiliation.", code="date_manquante")
        row.cancelled_at = row.cancelled_at or utcnow()
        await session.flush()
        _event(session, "résiliation", row, actor_id=actor_id,
               detail=f"Accès gardé jusqu'au {aware(row.expires_at):%d/%m/%Y %H:%M} UTC")
        change = Change("résiliation", _to_dict(row))
    await _after([change])
    return [change]


async def close_by_reference(reference: str, reason: str, *, actor_id=None) -> list[Change]:
    """Fin immédiate d'un abonnement précis (remboursement, paiement refusé, suspension)."""
    async with get_session() as session:
        await _lock(session, f"ref:{reference}")
        row = await _find(session, reference)
        if row is None:
            raise ShopSubscriptionError(f"Abonnement introuvable : {reference}", code="introuvable")
        await _lock(session, _target(row.role, row.discord_id))
        changes = await _close_rows(session, [row], reason, actor_id=actor_id)
    await _after(changes)
    return changes


async def close_by_id(sub_id: int, reason: str, *, actor_id=None) -> list[Change]:
    async with get_session() as session:
        row = await session.get(ShopSubscription, sub_id)
        if row is None:
            raise ShopSubscriptionError("Abonnement introuvable.", code="introuvable")
        await _lock(session, _target(row.role, row.discord_id))
        await session.refresh(row)
        changes = await _close_rows(session, [row], reason, actor_id=actor_id)
    await _after(changes)
    return changes


async def close_target(role: ShopRole, discord_id: int | str, reason: str, *,
                       sources: Iterable[str] | None = None, actor_id=None) -> list[Change]:
    """Termine toutes les raisons d'un bénéficiaire (ou seulement certaines origines)."""
    discord_id = str(discord_id)
    async with get_session() as session:
        await _lock(session, _target(role, discord_id))
        query = select(ShopSubscription).where(
            ShopSubscription.role == role, ShopSubscription.discord_id == discord_id,
            ShopSubscription.ended_at.is_(None),
        )
        if sources is not None:
            query = query.where(ShopSubscription.source.in_(tuple(sources)))
        rows = (await session.scalars(query.order_by(ShopSubscription.id))).all()
        changes = await _close_rows(session, rows, reason, actor_id=actor_id)
        if not rows and sources is None:
            # Accès sans aucune raison enregistrée (ligne ajoutée à la main en base).
            removed = (await session.execute(delete(ShopEntry).where(
                ShopEntry.role == role, ShopEntry.discord_id == discord_id))).rowcount
            if removed:
                ghost = ShopSubscription(role=role, discord_id=discord_id, source=SOURCE_LEGACY,
                                         ended_at=utcnow(), end_reason=reason[:64])
                session.add(ghost)
                await session.flush()
                _event(session, "fin", ghost, actor_id=actor_id, detail=reason)
                changes.append(Change("fin", _to_dict(ghost), lost=True))
    await _after(changes)
    return changes


async def close_due(now: Optional[datetime] = None) -> list[Change]:
    """Termine tout ce qui est arrivé à échéance (délai de grâce compris)."""
    now = now or utcnow()
    changes: list[Change] = []
    async with get_session() as session:
        rows = (await session.scalars(select(ShopSubscription).where(
            ShopSubscription.ended_at.is_(None),
            ShopSubscription.expires_at.is_not(None),
            ShopSubscription.expires_at <= now,
        ))).all()
        ids = [r.id for r in rows if cutoff(_to_dict(r)) <= now]
    # Une transaction par abonnement : un renouvellement arrivé entre-temps est relu.
    for sub_id in ids:
        try:
            async with get_session() as session:
                row = await session.get(ShopSubscription, sub_id)
                await _lock(session, _target(row.role, row.discord_id))
                await session.refresh(row)
                data = _to_dict(row)
                if row.ended_at is not None or cutoff(data) is None or cutoff(data) > now:
                    continue
                reason = "Non renouvelé" if renews(data) else "Arrivé à échéance"
                changes += await _close_rows(session, [row], reason)
        except Exception:
            log.exception("[BOUTIQUE] Fin de l'abonnement %s échouée", sub_id)
    await _after(changes)
    return changes


async def take_reminders(now: Optional[datetime] = None) -> list[dict]:
    """Accès qui vont vraiment s'arrêter dans REMINDER_BEFORE (résiliés ou offerts), une seule fois."""
    now = now or utcnow()
    async with get_session() as session:
        rows = (await session.scalars(select(ShopSubscription).where(
            ShopSubscription.ended_at.is_(None), ShopSubscription.reminded_at.is_(None),
            ShopSubscription.expires_at.is_not(None),
            ShopSubscription.expires_at > now, ShopSubscription.expires_at <= now + REMINDER_BEFORE,
        ))).all()
        out = []
        for row in rows:
            data = _to_dict(row)
            if renews(data):
                continue
            row.reminded_at = now
            out.append(data)
    return out


# ============================================================
# 🎁 Gold+ inclus dans le VIP
# ============================================================

def slots_limit() -> int:
    return max(0, settings.vip_gold_slots)


async def list_slots(user_id: int | str) -> list[dict]:
    async with get_session() as session:
        rows = (await session.scalars(select(ShopSubscription).where(
            ShopSubscription.source == SOURCE_VIP, ShopSubscription.payer_id == str(user_id),
            ShopSubscription.ended_at.is_(None),
        ).order_by(ShopSubscription.id))).all()
        return [_to_dict(r) for r in rows]


async def assign_slot(user_id: int | str, guild_id: int | str, *, actor_id=None, adopt: bool = False) -> list[Change]:
    """Attribue un des Gold+ inclus dans le VIP de user_id au serveur guild_id.

    Rejouable : un emplacement déjà attribué à ce serveur ne change rien.
    adopt (appels du site) : un Gold+ d'origine inconnue (ancien appel sans
    référence, accès d'avant la mise à jour) est remplacé par cet emplacement.
    """
    user_id, guild_id = str(user_id), str(guild_id)
    limit = slots_limit()
    async with get_session() as session:
        await _lock(session, _target(ShopRole.VIP, user_id), _target(ShopRole.GOLD_PLUS, guild_id))
        vip = await session.scalar(select(ShopEntry.id).where(
            ShopEntry.role == ShopRole.VIP, ShopEntry.discord_id == user_id))
        if vip is None:
            raise ShopSubscriptionError("Il faut être **VIP** pour attribuer un Gold+.", code="pas_vip")
        current = (await session.scalars(select(ShopSubscription).where(
            ShopSubscription.role == ShopRole.GOLD_PLUS, ShopSubscription.discord_id == guild_id,
            ShopSubscription.ended_at.is_(None)))).all()
        if any(s.source == SOURCE_VIP and s.payer_id == user_id for s in current):
            return []
        unknown = [s for s in current if s.reference is None and s.source in (SOURCE_LEGACY, SOURCE_SITE)]
        if not adopt and current or len(unknown) != len(current):
            raise ShopSubscriptionError("Ce serveur est **déjà Gold+** : garde ton emplacement pour un autre.",
                                        code="deja_gold")
        used = await session.scalar(select(func.count()).select_from(ShopSubscription).where(
            ShopSubscription.source == SOURCE_VIP, ShopSubscription.payer_id == user_id,
            ShopSubscription.ended_at.is_(None)))
        if used >= limit:
            raise ShopSubscriptionError(
                f"Tes **{limit} Gold+** inclus sont déjà attribués. Retires-en un pour changer de serveur.",
                code="plein")
        changes = await _open(
            session, ShopRole.GOLD_PLUS, guild_id, SOURCE_VIP, reference=f"vip:{user_id}:{guild_id}",
            payer_id=user_id, expires_at=None, cancelled=False, actor_id=actor_id or user_id, note=None)
        changes += await _close_rows(session, unknown, "Rattaché à un VIP", actor_id=actor_id)
    await _after(changes)
    return changes


async def release_slot(user_id: int | str, guild_id: int | str, *, actor_id=None) -> list[Change]:
    return await close_by_reference(f"vip:{user_id}:{guild_id}", "Retiré par le VIP", actor_id=actor_id or user_id)


# ============================================================
# 🔄 Synchronisation complète avec le site
# ============================================================

async def sync_site(items: list[dict], *, dry_run: bool = False, force: bool = False) -> tuple[dict, list[Change]]:
    """Aligne les abonnements « site » sur la liste complète envoyée par le site.

    items : [{role, discord_id, reference, payer_id, expires_at, cancelled}].
    Répare un appel perdu : ce qui manque est ajouté, ce qui n'existe plus
    côté site est terminé. Les cadeaux, emplacements VIP et lignes sans
    référence ne sont jamais touchés (ces dernières sont comptées à part).
    """
    wanted = {i["reference"]: i for i in items}
    if len(wanted) != len(items):
        raise ShopSubscriptionError("La même référence est envoyée plusieurs fois.", code="doublon")

    async with get_session() as session:
        rows = (await session.scalars(select(ShopSubscription).where(
            ShopSubscription.source == SOURCE_SITE, ShopSubscription.ended_at.is_(None)))).all()
        current = {r.reference: _to_dict(r) for r in rows if r.reference}
        unlinked = await session.scalar(select(func.count()).select_from(ShopSubscription).where(
            ShopSubscription.source.in_((SOURCE_SITE, SOURCE_LEGACY)),
            ShopSubscription.reference.is_(None), ShopSubscription.ended_at.is_(None)))

    to_close = [ref for ref in current if ref not in wanted]
    to_open = []
    for ref, item in wanted.items():
        cur = current.get(ref)
        if cur is None or cur["role"] is not item["role"] or cur["discord_id"] != item["discord_id"] \
                or (item["expires_at"] is not None and cur["expires_at"] != aware(item["expires_at"])) \
                or (item["payer_id"] and cur["payer_id"] != item["payer_id"]) \
                or (cur["cancelled_at"] is not None) != item["cancelled"]:
            to_open.append(item)

    report = {
        "recus": len(items), "a_jour": len(items) - len(to_open), "ajoutes_ou_modifies": len(to_open),
        "termines": len(to_close), "sans_reference": unlinked, "dry_run": dry_run,
        "references_terminees": to_close[:50],
    }
    if dry_run:
        return report, []
    if not force and len(to_close) > SYNC_MAX_CLOSE and len(to_close) > SYNC_MAX_CLOSE_RATIO * len(current):
        raise ShopSubscriptionError(
            f"Synchronisation refusée : elle terminerait {len(to_close)} abonnements sur {len(current)}. "
            "Vérifiez la liste, puis renvoyez-la avec force=true.", code="trop_de_fins")

    changes: list[Change] = []
    for item in to_open:
        changes += await open_subscription(
            item["role"], item["discord_id"], SOURCE_SITE, reference=item["reference"],
            payer_id=item["payer_id"], expires_at=item["expires_at"], cancelled=item["cancelled"])
    for ref in to_close:
        changes += await close_by_reference(ref, "Absent de la synchronisation du site")
    return report, changes


# ============================================================
# 📖 Lecture
# ============================================================

async def list_subscriptions(*, discord_id=None, payer_id=None, reference: Optional[str] = None,
                             active_only: bool = True, either_id=None, limit: int = 200) -> list[dict]:
    """either_id : bénéficiaire OU payeur (recherche de l'équipe)."""
    query = select(ShopSubscription)
    if discord_id is not None:
        query = query.where(ShopSubscription.discord_id == str(discord_id))
    if payer_id is not None:
        query = query.where(ShopSubscription.payer_id == str(payer_id))
    if either_id is not None:
        query = query.where(or_(ShopSubscription.discord_id == str(either_id),
                                ShopSubscription.payer_id == str(either_id)))
    if reference is not None:
        query = query.where(ShopSubscription.reference == reference)
    if active_only:
        query = query.where(ShopSubscription.ended_at.is_(None))
    async with get_session() as session:
        rows = (await session.scalars(query.order_by(ShopSubscription.id.desc()).limit(limit))).all()
        return [_to_dict(r) for r in rows]


async def list_events(discord_id: int | str | None = None, *, limit: int = 20) -> list[dict]:
    query = select(ShopEvent)
    if discord_id is not None:
        query = query.where(or_(ShopEvent.discord_id == str(discord_id), ShopEvent.payer_id == str(discord_id)))
    async with get_session() as session:
        rows = (await session.scalars(query.order_by(ShopEvent.id.desc()).limit(limit))).all()
        return [{"action": r.action, "role": r.role, "discord_id": r.discord_id, "source": r.source,
                 "reference": r.reference, "payer_id": r.payer_id, "actor_id": r.actor_id,
                 "detail": r.detail, "at": aware(r.created_at)} for r in rows]


async def overview() -> dict:
    """Chiffres pour /dev boutique : actifs par offre et par origine, fins proches."""
    now = utcnow()
    async with get_session() as session:
        rows = (await session.execute(select(
            ShopSubscription.role, ShopSubscription.source, func.count(),
        ).where(ShopSubscription.ended_at.is_(None)).group_by(ShopSubscription.role, ShopSubscription.source))).all()
        ending = await session.scalar(select(func.count()).select_from(ShopSubscription).where(
            ShopSubscription.ended_at.is_(None), ShopSubscription.expires_at.is_not(None),
            ShopSubscription.expires_at <= now + timedelta(days=7),
            or_(ShopSubscription.cancelled_at.is_not(None), ShopSubscription.source != SOURCE_SITE)))
        late = await session.scalar(select(func.count()).select_from(ShopSubscription).where(
            ShopSubscription.ended_at.is_(None), ShopSubscription.source == SOURCE_SITE,
            ShopSubscription.cancelled_at.is_(None), ShopSubscription.expires_at.is_not(None),
            ShopSubscription.expires_at <= now))
    counts: dict[ShopRole, dict[str, int]] = {r: {} for r in ShopRole}
    for role, source, n in rows:
        counts[role][source] = n
    return {"counts": counts, "ending_soon": ending, "late": late}


async def _after(changes: list[Change]) -> None:
    """Cache à jour tout de suite si un accès a changé."""
    for c in changes:
        log.info("[BOUTIQUE] %s : %s → %s (origine=%s, référence=%s)%s", c.action, c.sub["role"].value,
                 c.sub["discord_id"], c.sub["source"], c.sub["reference"],
                 " · accès ouvert" if c.gained else " · accès retiré" if c.lost else "")
    if any(c.gained or c.lost for c in changes):
        await bm.refresh_cache()
