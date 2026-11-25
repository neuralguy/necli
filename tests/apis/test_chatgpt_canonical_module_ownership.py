from __future__ import annotations

import asyncio

from necli.infrastructure.providers.chatgpt import auth, usage
from necli.infrastructure.providers.chatgpt_plugin import CHATGPT_PLUGIN


def test_usage_cache_is_not_duplicated_between_consumers(monkeypatch) -> None:
    usage.clear_chatgpt_usage_cache()
    async def access(**kwargs):
        return "token", "account"

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"rate_limit": {"primary_window": {
                "limit_window_seconds": 604800, "used_percent": 58.0,
            }}}

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, headers):
            assert headers["Authorization"] == "Bearer token"
            return Response()

    monkeypatch.setattr(usage, "get_chatgpt_access", access)
    monkeypatch.setattr(usage.httpx, "AsyncClient", Client)
    try:
        snapshot = asyncio.run(usage.refresh_chatgpt_usage(force=True))
        assert snapshot["remaining_percent"] == 42.0
        assert CHATGPT_PLUGIN.usage(provider_id="chatgpt") == snapshot
    finally:
        usage.clear_chatgpt_usage_cache()


def test_oauth_state_is_owned_by_canonical_module(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")
    auth.save_chatgpt_auth({"access_token": "a", "refresh_token": "r"})
    assert auth.load_chatgpt_auth() is not None
    assert auth.chatgpt_auth_status()["authenticated"] is True
    assert auth.clear_chatgpt_auth() is True
    assert auth.load_chatgpt_auth() is None

