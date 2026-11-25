from __future__ import annotations

import asyncio
import json

import pytest


def test_missing_aiohttp_transport_fails_explicitly(monkeypatch):
    """Direct access to an unavailable optional transport has an actionable error."""
    import necli.infrastructure.providers.anthropic as provider

    monkeypatch.setattr(provider, "aiohttp", None)
    instance = object.__new__(provider.AnthropicProvider)
    with pytest.raises(RuntimeError, match="aiohttp transport is unavailable"):
        asyncio.run(instance._aiohttp_post_raw(params={}))

    async def read_sse():
        stream = instance._aiohttp_sse_parse(params={}, current_blocks={}, usage_acc={})
        await anext(stream)

    with pytest.raises(RuntimeError, match="aiohttp transport is unavailable"):
        asyncio.run(read_sse())




def test_docx_revision_key_still_uses_json_and_stays_stable():
    """Moving the stdlib JSON import cannot change serialized revision identity."""
    from necli.infrastructure.documents.docx.generate import _rev_key
    from necli.infrastructure.documents.docx.models import RevisionInfo, Run

    run = Run(text="edited", ins=RevisionInfo(author="first", id="4"))
    assert json.loads(_rev_key(run)) == ["first", None, "4", None, None, None]
    assert _rev_key(Run(text="plain")) == ""
