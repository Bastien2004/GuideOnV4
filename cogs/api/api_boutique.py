"""
cogs/api/api_boutique.py — API de la boutique GuideOn (appelée par le backend du site).

Routes historiques, au même contrat (chemins, corps, réponses) :
  GET  /boutique · GET /boutique/{role} · POST /boutique/add · POST /boutique/remove

Nouveau (2026-12) :
  - /boutique/add et /boutique/remove acceptent en plus reference, payer_id,
    expires_at… (facultatifs) ;
  - /abonnements… : résiliation à échéance, fin immédiate, synchronisation
    complète, journal, Gold+ inclus dans les VIP.

Toutes les routes exigent le jeton API et s'exécutent sur la boucle du bot.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, field_validator

from cogs.api.base import app, on_bot_loop, require_token
from utils.boutique.effects import schedule_effects
from utils.db.models.boutique import ShopRole
from utils.managers import boutique_manager as bm
from utils.managers import boutique_subscription_manager as subs

log = logging.getLogger(__name__)


# ============================================================
# 📋 Types
# ============================================================

def _discord_id(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{15,20}", value.strip()):
        raise ValueError("Identifiant Discord invalide (15 à 20 chiffres).")
    return value.strip()


def _utc(value: datetime) -> datetime:
    """Une date sans fuseau est lue en UTC."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


DiscordId = Annotated[str, BeforeValidator(_discord_id)]
UtcDate = Annotated[datetime, AfterValidator(_utc)]
Reference = Annotated[str, Field(min_length=3, max_length=128, pattern=r"^[A-Za-z0-9_.\-]+$")]


class _RoleBody(BaseModel):
    role: str
    discord_id: DiscordId

    @field_validator("role")
    @classmethod
    def _valid_role(cls, v: str) -> str:
        bm.role_from_str(v)
        return v


class ShopPayload(_RoleBody):
    """Corps de /boutique/add et /boutique/remove. Seuls role et discord_id sont obligatoires."""

    reference: Reference | None = None        # ID de l'abonnement PayPal
    payer_id: DiscordId | None = None         # ID Discord de l'acheteur
    expires_at: UtcDate | None = None         # fin de la période payée (prochaine échéance)
    reason: str | None = Field(default=None, max_length=64)
    notify: bool = True                       # False : aucun MP


class CancelBody(BaseModel):
    reference: Reference
    expires_at: UtcDate | None = None
    notify: bool = True


class EndBody(BaseModel):
    reference: Reference
    reason: str = Field(default="Terminé par le site", max_length=64)
    notify: bool = True


class SyncItem(_RoleBody):
    reference: Reference
    payer_id: DiscordId | None = None
    expires_at: UtcDate | None = None
    cancelled: bool = False


class SyncBody(BaseModel):
    abonnements: list[SyncItem] = Field(max_length=20_000)
    dry_run: bool = False
    force: bool = False
    notify: bool = False


class SlotBody(BaseModel):
    user_id: DiscordId
    guild_id: DiscordId
    notify: bool = True


# ============================================================
# 🔩 Fonctions utilitaires
# ============================================================

_STATUS = {"introuvable": 404, "date_manquante": 422, "doublon": 422}


def _http(exc: subs.ShopSubscriptionError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 409),
                         detail={"code": exc.code, "message": exc.message.replace("**", "")})


def _public(sub: dict) -> dict:
    out = {k: v for k, v in sub.items() if k not in ("role", "reminded_at")}
    out["role"] = sub["role"].value
    out["actif"] = sub["ended_at"] is None
    out["coupure"] = subs.cutoff(sub)
    return out


def _effects(changes: list, notify: bool) -> None:
    bot = getattr(app.state, "bot", None)
    if bot is not None:
        schedule_effects(bot, changes, notify=notify)


def _role_or_400(role: str) -> ShopRole:
    try:
        return bm.role_from_str(role)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Rôle inconnu : {role!r}")


# ============================================================
# 💰 Routes historiques
# ============================================================

@app.get("/boutique", dependencies=[Depends(require_token)])
@on_bot_loop
async def get_all(request: Request):
    return await bm.list_entries()


@app.get("/boutique/{role}", dependencies=[Depends(require_token)])
@on_bot_loop
async def get_role(request: Request, role: str):
    shop_role = _role_or_400(role)
    data = await bm.list_entries(shop_role)
    return data[shop_role.value]


@app.post("/boutique/add", dependencies=[Depends(require_token)])
@on_bot_loop
async def add(request: Request, payload: ShopPayload):
    """Ouvre ou renouvelle. Rejouable : même référence = même abonnement."""
    role = _role_or_400(payload.role)
    changes = await subs.open_subscription(
        role, payload.discord_id, subs.SOURCE_SITE, reference=payload.reference,
        payer_id=payload.payer_id, expires_at=payload.expires_at)
    _effects(changes, payload.notify)
    return {
        "created": any(c.gained for c in changes),
        "role": role.value,
        "discord_id": payload.discord_id,
        "action": changes[-1].action,
        "abonnement": _public(changes[-1].sub),
    }


@app.post("/boutique/remove", dependencies=[Depends(require_token)])
@on_bot_loop
async def remove(request: Request, payload: ShopPayload):
    """
    Avec reference : termine seulement cet abonnement. Sans : comme avant, retire
    l'accès (tout sauf un Gold+ offert par le VIP de quelqu'un d'autre).
    """
    role = _role_or_400(payload.role)
    reason = payload.reason or "Terminé par le site"
    if payload.reference:
        try:
            changes = await subs.close_by_reference(payload.reference, reason)
        except subs.ShopSubscriptionError as exc:
            if exc.code != "introuvable":
                raise _http(exc) from exc
            changes = []
    else:
        changes = await subs.close_target(
            role, payload.discord_id, reason,
            sources=(subs.SOURCE_SITE, subs.SOURCE_MANUAL, subs.SOURCE_LEGACY))
        if not changes and not await subs.list_subscriptions(discord_id=payload.discord_id):
            changes = await subs.close_target(role, payload.discord_id, reason)
    _effects(changes, payload.notify)
    return {
        "deleted": bool(changes),
        "role": role.value,
        "discord_id": payload.discord_id,
        "still_active": await bm.is_member_async(role, payload.discord_id),
    }


# ============================================================
# 🔁 Abonnements
# ============================================================

@app.get("/abonnements", dependencies=[Depends(require_token)])
@on_bot_loop
async def subscriptions(request: Request, discord_id: str | None = None, payer_id: str | None = None,
                        reference: str | None = None, tous: bool = False):
    """Abonnements d'un bénéficiaire, d'un payeur ou d'une référence (tous=true : terminés compris)."""
    if not (discord_id or payer_id or reference):
        raise HTTPException(status_code=422, detail="Indiquez discord_id, payer_id ou reference.")
    rows = await subs.list_subscriptions(discord_id=discord_id, payer_id=payer_id,
                                         reference=reference, active_only=not tous)
    return {"abonnements": [_public(r) for r in rows]}


@app.post("/abonnements/resilier", dependencies=[Depends(require_token)])
@on_bot_loop
async def cancel(request: Request, body: CancelBody):
    """Renouvellement arrêté : l'accès reste jusqu'à expires_at, puis le bot le coupe seul."""
    try:
        changes = await subs.cancel_renewal(body.reference, ends_at=body.expires_at)
    except subs.ShopSubscriptionError as exc:
        raise _http(exc) from exc
    _effects(changes, body.notify)
    rows = await subs.list_subscriptions(reference=body.reference, active_only=False)
    return {"abonnement": _public(rows[0])}


@app.post("/abonnements/terminer", dependencies=[Depends(require_token)])
@on_bot_loop
async def end(request: Request, body: EndBody):
    """Coupe tout de suite (rétractation, remboursement, paiement refusé, suspension)."""
    try:
        changes = await subs.close_by_reference(body.reference, body.reason)
    except subs.ShopSubscriptionError as exc:
        raise _http(exc) from exc
    _effects(changes, body.notify)
    rows = await subs.list_subscriptions(reference=body.reference, active_only=False)
    return {"abonnement": _public(rows[0]),
            "still_active": await bm.is_member_async(rows[0]["role"], rows[0]["discord_id"])}


@app.post("/abonnements/sync", dependencies=[Depends(require_token)])
@on_bot_loop
async def sync(request: Request, body: SyncBody):
    """
    Liste COMPLÈTE des abonnements actifs du site. Répare les appels perdus.
    À lancer 1 fois par jour ; dry_run=true montre ce qui changerait.
    """
    items = [{"role": bm.role_from_str(i.role), "discord_id": i.discord_id, "reference": i.reference,
              "payer_id": i.payer_id, "expires_at": i.expires_at, "cancelled": i.cancelled}
             for i in body.abonnements]
    try:
        report, changes = await subs.sync_site(items, dry_run=body.dry_run, force=body.force)
    except subs.ShopSubscriptionError as exc:
        raise _http(exc) from exc
    _effects(changes, body.notify)
    return report


@app.get("/abonnements/journal", dependencies=[Depends(require_token)])
@on_bot_loop
async def journal(request: Request, discord_id: str | None = None, limit: int = 50):
    return {"evenements": await subs.list_events(discord_id, limit=max(1, min(limit, 200)))}


# ============================================================
# 🎁 Gold+ inclus dans un VIP
# ============================================================

async def _slots(user_id: str) -> dict:
    rows = await subs.list_slots(user_id)
    return {"user_id": user_id, "vip": bm.is_vip_id(user_id), "limite": subs.slots_limit(),
            "utilises": len(rows), "serveurs": [r["discord_id"] for r in rows]}


@app.get("/abonnements/vip/{user_id}", dependencies=[Depends(require_token)])
@on_bot_loop
async def vip_slots(request: Request, user_id: DiscordId):
    return await _slots(user_id)


@app.post("/abonnements/vip/attribuer", dependencies=[Depends(require_token)])
@on_bot_loop
async def vip_assign(request: Request, body: SlotBody):
    try:
        changes = await subs.assign_slot(body.user_id, body.guild_id, adopt=True)
    except subs.ShopSubscriptionError as exc:
        raise _http(exc) from exc
    _effects(changes, body.notify)
    return await _slots(body.user_id)


@app.post("/abonnements/vip/retirer", dependencies=[Depends(require_token)])
@on_bot_loop
async def vip_release(request: Request, body: SlotBody):
    try:
        changes = await subs.release_slot(body.user_id, body.guild_id)
    except subs.ShopSubscriptionError as exc:
        raise _http(exc) from exc
    _effects(changes, body.notify)
    return await _slots(body.user_id)
