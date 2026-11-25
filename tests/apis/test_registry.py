from __future__ import annotations

import json
import threading
from unittest.mock import Mock

import pytest

from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.infrastructure.providers.provider_plugins import ProviderPlugin, ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


class StubProvider:
    """Stand in for a registry-created provider instance"""

    def __init__(self, provider_id: str, model_id: str) -> None:
        self.provider_id = provider_id
        self.model_id = model_id

    def spend_usage(self, usage: dict) -> None:
        """Accept usage without touching any credential store"""
        return None


def _fresh_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ProviderRegistry, list[tuple[str, str]]]:
    """Build an isolated registry, exercising instance ownership (no globals)."""
    configuration = Mock()
    configuration.list_api_configs.return_value = []
    configuration.list_routers.return_value = []
    plugins = ProviderPluginRegistry(
        plugins=[
            ProviderPlugin(provider_types=("chatgpt",), api_formats=(), factory=Mock()),
            ProviderPlugin(
                provider_types=("openai_compatible",), api_formats=("openai",), factory=Mock()
            ),
            ProviderPlugin(provider_types=(), api_formats=(), factory=Mock()),
        ]
    )
    module = ProviderRegistry(
        configuration=configuration,
        plugins=plugins,
        settings=Mock(),
        definitions_directory=__import__("pathlib").Path("/nonexistent/necli-provider-definitions"),
    )
    created: list[tuple[str, str]] = []

    def _fake_create(*, defn: ApiProviderDefinition, model_id: str, **kwargs) -> StubProvider:
        created.append((defn.id, model_id))
        return StubProvider(provider_id=defn.id, model_id=model_id)

    monkeypatch.setattr(module, "_create_instance", _fake_create)
    return module, created


def _definition(provider_id: str, **overrides) -> ApiProviderDefinition:
    """Build one ApiProviderDefinition for registry scenarios"""
    values = {
        "id": provider_id,
        "name": provider_id,
        "type": "openai_compatible",
        "base_url": "https://example.invalid/v1",
        "models": [ApiModelInfo(id="m-1", display_name="M One")],
        "default_model": "m-1",
        "enabled": True,
    }
    values.update(overrides)
    return ApiProviderDefinition(**values)


def test_loader_skips_missing_definitions_dir(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Assert an absent definitions directory loads an empty registry"""
    module, _created = _fresh_registry(monkeypatch)
    module._definitions_directory = tmp_path / "missing"
    module.load_all()

    assert module.get_definitions() == {}


def test_loader_parses_builtin_definitions(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Assert builtin JSON definitions are parsed and stored"""
    module, _created = _fresh_registry(monkeypatch)
    definitions_dir = tmp_path / "definitions"
    definitions_dir.mkdir()
    payload = {
        "id": "builtin",
        "name": "Builtin",
        "type": "openai_compatible",
        "base_url": "https://example.invalid/v1",
        "models": [{"id": "m-1", "display_name": "M One"}],
        "default_model": "m-1",
    }
    (definitions_dir / "builtin.json").write_text(json.dumps(payload), encoding="utf-8")
    (definitions_dir / "_ignored.json").write_text(json.dumps({"id": "skip"}), encoding="utf-8")
    (definitions_dir / "broken.json").write_text("{ not json", encoding="utf-8")
    module._definitions_directory = definitions_dir
    module.load_all()

    loaded = module.get_definitions()

    assert set(loaded) == {"builtin"}
    assert loaded["builtin"].models[0].id == "m-1"
    assert loaded["builtin"].api_format == "openai"


def test_loader_rejects_invalid_definition_files(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Assert malformed builtin JSON files are skipped without breaking the load"""
    module, _created = _fresh_registry(monkeypatch)
    definitions_dir = tmp_path / "definitions"
    definitions_dir.mkdir()
    (definitions_dir / "root_array.json").write_text("[1, 2]", encoding="utf-8")
    (definitions_dir / "no_id.json").write_text(json.dumps({"name": "x"}), encoding="utf-8")
    module._definitions_directory = definitions_dir
    module.load_all()

    assert module.get_definitions() == {}


def test_get_provider_unknown_id_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert an unknown provider id raises KeyError with available ids"""
    module, _created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()

    with pytest.raises(KeyError, match="ghost"):
        module.get_provider(provider_id="ghost", model_id="m-1")


def test_get_provider_disabled_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert a disabled provider definition raises ValueError"""
    module, _created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["off"] = _definition("off", enabled=False)

    with pytest.raises(ValueError, match="disabled"):
        module.get_provider(provider_id="off", model_id="m-1")


def test_get_provider_creates_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert a known enabled provider returns the created instance"""
    module, created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")

    module.get_provider(provider_id="p1", model_id="m-1")

    assert created == [("p1", "m-1")]


def test_get_provider_caches_instances(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert identical (provider, model, kwargs) requests reuse one instance"""
    module, created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")

    first = module.get_provider(provider_id="p1", model_id="m-1", temperature=0.2)
    second = module.get_provider(provider_id="p1", model_id="m-1", temperature=0.2)

    assert first is second
    assert len(created) == 1


def test_get_provider_kwargs_change_cache_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert different kwargs produce distinct cached instances"""
    module, created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")

    first = module.get_provider(provider_id="p1", model_id="m-1", temperature=0.2)
    second = module.get_provider(provider_id="p1", model_id="m-1", temperature=0.7)

    assert first is not second
    assert len(created) == 2


def test_get_provider_frozen_kwargs_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert nested kwargs freeze into a deterministic cache key"""
    module, _created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")

    first = module.get_provider(
        provider_id="p1", model_id="m-1", extra={"a": [1, 2], "b": {"c": 3}}
    )
    second = module.get_provider(
        provider_id="p1", model_id="m-1", extra={"b": {"c": 3}, "a": [1, 2]}
    )

    assert first is second


def test_get_provider_caches_creation_races(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert concurrent creation yields one shared instance"""
    module, created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")
    results: list[StubProvider] = []
    barrier = threading.Barrier(4)

    def _worker() -> None:
        """Request one provider from a competing thread"""
        barrier.wait()
        results.append(module.get_provider(provider_id="p1", model_id="m-1", temperature=0.5))

    threads = [threading.Thread(target=_worker) for _ in range(4)]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert len(results) == 4
    assert all(item is results[0] for item in results)
    assert len(created) == 1


def test_invalidate_provider_instances(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert instance cache clearing forces reconstruction"""
    module, created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")
    first = module.get_provider(provider_id="p1", model_id="m-1")
    module.invalidate_provider_instances()
    second = module.get_provider(provider_id="p1", model_id="m-1")

    assert first is not second
    assert len(created) == 2


def test_plugin_matching_prefers_exact_type_over_wildcard() -> None:
    """Assert a wildcard custom plugin cannot shadow the exact type plugin"""
    definition = _definition("custom-id", type="chatgpt", api_format="anthropic")

    _registry, _created = _fresh_registry(pytest.MonkeyPatch())
    plugin = _registry._plugins.get(definition=definition)

    assert plugin.provider_types == ("chatgpt",)


def test_reload_providers_resets_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert a full reload rebuilds definitions and clears the instance cache"""
    module, _created = _fresh_registry(monkeypatch)
    module._loaded = True
    module._definitions.clear()
    module._definitions["p1"] = _definition("p1")
    first = module.get_provider(provider_id="p1", model_id="m-1")
    reset_calls: list[bool] = []

    def _fake_reset() -> None:
        """Record one apis cache reset"""
        reset_calls.append(True)

    monkeypatch.setattr(module._configuration, "reset_apis_cache", _fake_reset)
    module._definitions["gone"] = _definition("gone")
    module.reload_providers()

    assert reset_calls == [True]
    assert module.get_definitions() == {}
    module.register_ephemeral_provider(definition=_definition("p1"))
    assert module.get_provider(provider_id="p1", model_id="m-1") is not first
