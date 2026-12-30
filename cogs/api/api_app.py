"""
cogs/api/api_app.py — API ONU + démarrage du serveur (la boutique est dans api_boutique.py).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uvicorn

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, field_validator

from utils.managers import boutique_manager as bm
from utils.managers import onu_manager as om
from utils.settings import settings

from cogs.api.base import app, on_bot_loop, require_token

log = logging.getLogger(__name__)


# ============================================================
# ☕ Schémas — ONU
# ============================================================

class ONUConfigUpdate(BaseModel):
    """Modèle pour mise à jour config ONU."""

    guild_id: int
    jour_onu: int | None = None
    pre_heure: int | None = None
    pre_minute: int | None = None
    ann_heure: int | None = None
    ann_minute: int | None = None
    timezone: str = "Europe/Paris"
    ping_mp: bool = False
    ping_list: dict | list | None = None
    role_id: int | None = None
    channel_id: int | None = None
    image_name: str | None = None
    join_url: str | None = None
    enabled: bool = True

    @field_validator("ping_list", mode="before")
    @classmethod
    def convert_ping_list(cls, v):
        """Convertir list en dict vide si nécessaire"""
        if isinstance(v, list):
            return {}
        return v or {}


class ONUPingPayload(BaseModel):
    discord_id: int
    name: str | None = None

    @field_validator("discord_id", mode="before")
    @classmethod
    def convert_discord_id(cls, v):
        """Convertir string en int si nécessaire"""
        if isinstance(v, str):
            return int(v)
        return v


# ============================================================
# ❤️ Endpoints — Health
# ============================================================

@app.get("/health")
async def health(request: Request):
    age = bm.cache_age_seconds()
    return {
        "status": "ok",
        "cache_ready": bm.cache_is_ready(),
        "cache_age_seconds": None if age == float("inf") else round(age, 1),
    }


# ============================================================
# ☕ Endpoints — ONU
# ============================================================

@app.get("/onu/{guild_id}", dependencies=[Depends(require_token)])
@on_bot_loop
async def get_onu_config(request: Request, guild_id: int):
    config = await om.get_config(guild_id)
    if config is None:
        raise HTTPException(status_code=404, detail="Config ONU non trouvée")
    return config


@app.post("/onu/update_all", dependencies=[Depends(require_token)])
@on_bot_loop
async def update_onu_config(request: Request, config: ONUConfigUpdate):
    try:
        return await om.update_full_config(config.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/onu/{guild_id}/ping/add", dependencies=[Depends(require_token)])
@on_bot_loop
async def add_onu_ping(request: Request, guild_id: int, ping: ONUPingPayload):
    try:
        return await om.add_ping(guild_id, ping.discord_id, ping.name or "Unknown")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/onu/{guild_id}/ping/remove", dependencies=[Depends(require_token)])
@on_bot_loop
async def remove_onu_ping(request: Request, guild_id: int, discord_id: int):
    try:
        return await om.remove_ping(guild_id, discord_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ============================================================
# ⚙️ RUNNER
# ============================================================

def run_api_server() -> threading.Thread:
    """Démarre le serveur API unifiée."""

    from cogs.api.base import MIN_API_TOKEN_LENGTH
    if len(settings.api_token or "") < MIN_API_TOKEN_LENGTH:
        log.error(
            "[API] API_TOKEN absent ou trop court (< %d caractères) : toutes les requêtes "
            "de l'API seront refusées. Définissez API_TOKEN dans l'environnement.",
            MIN_API_TOKEN_LENGTH,
        )

    def _serve() -> None:
        config = uvicorn.Config(
            app,
            host=settings.api_host,
            port=settings.api_port,
            log_level=settings.log_level.lower(),
            loop="asyncio",
        )
        server = uvicorn.Server(config)
        asyncio.run(server.serve())

    thread = threading.Thread(target=_serve, name="guideon-api", daemon=True)
    thread.start()
    log.info("[API] API démarrée sur %s:%s", settings.api_host, settings.api_port)
    return thread