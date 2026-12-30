"""
cogs/api/base.py — App FastAPI unifiée partagée par tous les modules.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import secrets
import typing
import discord

from fastapi import FastAPI, Request, status, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi import Depends
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from utils.settings import settings
from fastapi.responses import JSONResponse


log = logging.getLogger(__name__)

BOT_LOOP_TIMEOUT_SECONDS = 25.0


# ============================================================
# 📡 App + Rate Limiter (singleton partagé)
# ============================================================

limiter = Limiter(key_func=get_remote_address)

app = FastAPI(
    title="GuideON",
    version="4.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def _rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": "Trop de **requêtes**, réessayez plus tard."},
    )


# ============================================================
# 🚧 Auth Bearer
# ============================================================

_bearer = HTTPBearer(auto_error=True)


MIN_API_TOKEN_LENGTH = 32


def require_token(creds: HTTPAuthorizationCredentials = Depends(_bearer)) -> None:
    """Vérification du Token.

    Fermé par défaut : sans API_TOKEN configuré (ou trop court), TOUTES les
    requêtes sont refusées. Comparaison en temps constant.
    """
    expected = settings.api_token or ""
    if len(expected) < MIN_API_TOKEN_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API désactivée : API_TOKEN n'est pas configuré.",
        )
    if creds.scheme.lower() != "bearer" or not secrets.compare_digest(
        creds.credentials.encode(), expected.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token **invalide**.",
        )

# ============================================================
# 🧵 Exécution sur la boucle du bot
# ============================================================

def on_bot_loop(fn):
    """Décorateur : le handler s'exécute sur la boucle asyncio du bot.

    L'API tourne dans son propre thread. Les caches et verrous des managers
    appartiennent à la boucle du bot : les utiliser depuis celle de l'API peut
    lever « bound to a different event loop » ou bloquer la requête pour
    toujours (constaté sur /boutique/add, audit 2026-12). Contrairement à
    api_dashboard._run, le bot n'a pas besoin d'être « ready » : une vente
    reçue pendant un démarrage est bien enregistrée.
    """

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        bot = getattr(app.state, "bot", None)
        loop = getattr(bot, "loop", None)
        if not isinstance(loop, asyncio.AbstractEventLoop) or loop is asyncio.get_running_loop():
            return await fn(*args, **kwargs)
        future = asyncio.run_coroutine_threadsafe(fn(*args, **kwargs), loop)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), BOT_LOOP_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            raise HTTPException(status_code=504, detail="Le bot a mis trop de temps à répondre.")

    # Annotations résolues ici : le module du handler, pas celui-ci (selon les versions de FastAPI).
    hints = typing.get_type_hints(fn, include_extras=True)
    signature = inspect.signature(fn)
    wrapper.__signature__ = signature.replace(parameters=[
        p.replace(annotation=hints.get(name, p.annotation)) for name, p in signature.parameters.items()
    ])
    return wrapper
