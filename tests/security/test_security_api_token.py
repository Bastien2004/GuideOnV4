"""
Proof (cybedefend-audit): the API must not accept a token written in the code.

utils/settings.py gives `api_token` a default value, committed in the repository.
A deployment whose environment does not set API_TOKEN starts with that value, and
anyone who has read the repository opens every route behind `require_token`
(dashboard of every server, boutique, staff, ONU, notations).

The test never holds the value: it reads it from the Settings class.

Raw run (each proof fails on its own assertion):
    pytest --runxfail tests/security/test_security_api_token.py
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError


@pytest.mark.xfail(strict=True, reason="cybedefend-audit audit/insecure-default")
def test_security_api_refuses_a_token_written_in_the_code_when_api_token_is_unset(monkeypatch):
    # A deployment that sets DISCORD_TOKEN but not API_TOKEN, and has no .env file.
    monkeypatch.setenv("DISCORD_TOKEN", "test-discord-token")
    monkeypatch.delenv("API_TOKEN", raising=False)

    from utils import settings as settings_module

    try:
        fresh = settings_module.Settings(_env_file=None)
    except ValidationError:
        return  # the bot refuses to start without API_TOKEN: the guarantee holds

    committed_default = settings_module.Settings.model_fields["api_token"].default
    if not isinstance(committed_default, str) or not committed_default:
        return  # no token written in the code

    import cogs.api.base as base
    import cogs.api.api_dashboard  # noqa: F401  registers the /dashboard routes

    monkeypatch.setattr(base, "settings", fresh)
    client = TestClient(base.app)

    response = client.get(
        "/dashboard/guilds",
        headers={
            "Authorization": f"Bearer {committed_default}",
            "X-Discord-User-Id": "123456789012345678",
        },
    )

    assert response.status_code == 401, (
        "With API_TOKEN unset, the token written in utils/settings.py opened the API: "
        f"GET /dashboard/guilds answered {response.status_code} past the token check "
        f"({response.json()})"
    )
