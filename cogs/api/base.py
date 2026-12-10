"""
cogs/api/base.py — App FastAPI unifiée partagée par tous les modules.
"""

from __future__ import annotations

import logging
import secrets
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