from __future__ import annotations

import asyncio

from necli.infrastructure.providers.chatgpt import usage
from necli.infrastructure.providers.chatgpt_plugin import CHATGPT_PLUGIN


def test_plugin_usage_hook_serves_refreshed_snapshot(monkeypatch) -> None:
    """Assert the plugin usage hook serves the snapshot stored by one refresh"""
    usage.clear_chatgpt_usage_cache()
    assert CHATGPT_PLUGIN.usage(provider_id="chatgpt") == {}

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
        assert snapshot is not None
        assert snapshot["remaining_percent"] == 42.0
        assert CHATGPT_PLUGIN.usage(provider_id="chatgpt") == snapshot
    finally:
        usage.clear_chatgpt_usage_cache()
