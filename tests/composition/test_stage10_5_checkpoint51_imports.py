from __future__ import annotations

import asyncio

from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.configuration.paths import resource_path
from necli.infrastructure.providers.chatgpt import usage


class RegistryStub:
    def __init__(self, *, proxy: str | None) -> None:
        self.proxy = proxy
        self.calls = 0

    def get_definitions(self) -> dict[str, ApiProviderDefinition]:
        self.calls += 1
        return (
            {}
            if self.proxy is None
            else {
                "chatgpt-test": ApiProviderDefinition(
                    id="chatgpt-test", name="test", type="chatgpt", base_url="", proxy=self.proxy
                )
            }
        )


def test_connected_refresh_uses_own_registry_and_proxy(monkeypatch):
    """Two active terminal runs must not select each other's provider configuration."""
    monkeypatch.setattr(usage, "chatgpt_auth_status", lambda **kwargs: {"authenticated": True})
    calls: list[tuple[bool, str]] = []

    async def fake_refresh(*, provider_id, force=False, proxy=""):
        assert provider_id == "chatgpt-test"
        calls.append((force, proxy))
        await asyncio.sleep(0)
        return {"proxy": proxy}

    monkeypatch.setattr(usage, "refresh_chatgpt_usage", fake_refresh)
    first, second = RegistryStub(proxy="http://first"), RegistryStub(proxy="http://second")

    async def run():
        return await asyncio.gather(
            usage.refresh_connected_chatgpt_usage(registry=first, force=True),
            usage.refresh_connected_chatgpt_usage(registry=second),
        )

    assert asyncio.run(run()) == [{"proxy": "http://first"}, {"proxy": "http://second"}]
    assert calls == [(True, "http://first"), (False, "http://second")]
    assert first.calls == second.calls == 1


def test_connected_refresh_skips_unauthenticated_and_missing_definition(monkeypatch):
    monkeypatch.setattr(usage, "chatgpt_auth_status", lambda **kwargs: {"authenticated": False})
    registry = RegistryStub(proxy="http://private")
    assert asyncio.run(usage.refresh_connected_chatgpt_usage(registry=registry)) is None
    assert registry.calls == 1

    monkeypatch.setattr(usage, "chatgpt_auth_status", lambda **kwargs: {"authenticated": True})
    registry = RegistryStub(proxy=None)
    assert asyncio.run(usage.refresh_connected_chatgpt_usage(registry=registry)) is None
    assert registry.calls == 1


def test_scheduled_connected_refresh_passes_registry_and_drains_task(monkeypatch):
    monkeypatch.setattr(usage, "chatgpt_auth_status", lambda **kwargs: {"authenticated": True})
    calls: list[str] = []

    async def fake_refresh(*, provider_id, force=False, proxy=""):
        assert provider_id == "chatgpt-test"
        calls.append(proxy)
        return {}

    monkeypatch.setattr(usage, "refresh_chatgpt_usage", fake_refresh)
    registry = RegistryStub(proxy="http://scheduled")

    async def run():
        usage.schedule_connected_chatgpt_usage_refresh(registry=registry)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert calls == ["http://scheduled"]
    assert registry.calls == 1
    assert not usage._background_tasks


def test_resource_path_uses_filesystem_contract_and_never_imports_bundle(tmp_path, monkeypatch):
    from necli.infrastructure.configuration import paths

    root = tmp_path / "dist" / "src"
    (root / "necli" / "resources" / "bundle").mkdir(parents=True)
    expected = root / "necli" / "resources" / "bundle" / "locales" / "en.json"
    expected.parent.mkdir(parents=True)
    expected.write_text("{}", encoding="utf-8")
    fake_source = root / "necli" / "infrastructure" / "configuration" / "paths.py"
    fake_source.parent.mkdir(parents=True)
    fake_source.touch()
    monkeypatch.setattr(paths, "__file__", str(fake_source))

    assert resource_path("_bundle", "locales", "en.json") == expected
    assert (
        resource_path("_bundle", "missing.txt")
        == root / "necli" / "resources" / "bundle" / "missing.txt"
    )
