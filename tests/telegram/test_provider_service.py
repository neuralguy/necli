from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.providers import ProviderCommand
from necli.infrastructure.providers.config import ApiConfiguration
from necli.interfaces.telegram import credentials, provider_models
from necli.interfaces.telegram import providers as provider_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState


class Settings:
    def __init__(self):
        self.values = {}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


@pytest.fixture
def frontend(tmp_path):
    """Use the actual composed provider registry isolated from user settings."""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    bundle = create_provider_services(
        configuration=configuration,
        settings=Settings(),
        definitions_directory=tmp_path / "definitions",
    )
    return SimpleNamespace(
        providers=bundle.providers,
        settings=Settings(),
        runtime=SimpleNamespace(refresh_active_model=AsyncMock()),
    )


def dependencies(frontend):
    return dict(
        services=frontend,
        bridge=SimpleNamespace(answer_callback=AsyncMock()),
        state=TelegramMenuState(diagnostics=Mock()),
        localization=SimpleNamespace(t=lambda *, key, **values: key),
    )


def add_sample(frontend):
    return frontend.providers.execute(
        command=ProviderCommand(
            provider_id="sample",
            action="template_create",
            values={"template_id": "anthropic"},
        )
    )


async def resolved(value):
    return value


def test_provider_list_includes_created_provider(frontend):
    add_sample(frontend)
    providers = provider_menu._providers_list(providers=frontend.providers)
    assert [provider.descriptor.id for provider in providers] == ["sample"]


def test_prompt_cache_toggle_updates_provider(frontend, monkeypatch):
    add_sample(frontend)
    assert frontend.providers.get_provider(provider_id="sample").prompt_cache is True
    monkeypatch.setattr(provider_menu, "show_provider_detail", AsyncMock())
    asyncio.run(
        provider_menu.toggle_prompt_cache(
            cb=object(), provider_id="sample", **dependencies(frontend)
        )
    )
    assert frontend.providers.get_provider(provider_id="sample").prompt_cache is False


def test_streaming_toggle_updates_provider_and_refreshes_model(frontend, monkeypatch):
    add_sample(frontend)
    assert frontend.providers.get_provider(provider_id="sample").streaming is True
    monkeypatch.setattr(provider_menu, "show_provider_detail", AsyncMock())
    asyncio.run(
        provider_menu.toggle_streaming(cb=object(), provider_id="sample", **dependencies(frontend))
    )
    assert frontend.providers.get_provider(provider_id="sample").streaming is False
    frontend.runtime.refresh_active_model.assert_awaited_once()


def test_add_provider_uses_matching_template(frontend, monkeypatch):
    monkeypatch.setattr(
        provider_menu,
        "input_sequence",
        lambda **kwargs: resolved(("sample", "Sample", "https://custom.invalid", "anthropic", "")),
    )
    monkeypatch.setattr(provider_menu, "show_providers", AsyncMock())
    asyncio.run(provider_menu.add_provider_flow(cb=object(), **dependencies(frontend)))
    view = frontend.providers.get_provider(provider_id="sample")
    assert view.descriptor.name == "Sample"
    assert view.base_url == "https://custom.invalid"


def test_adding_credentials_and_model_persists_provider_data(frontend, monkeypatch):
    add_sample(frontend)
    monkeypatch.setattr(
        credentials, "input_sequence", lambda **kwargs: resolved(("secret", "Main", ""))
    )
    monkeypatch.setattr(credentials, "show_keys", AsyncMock())
    asyncio.run(
        credentials.add_key_flow(cb=object(), provider_id="sample", **dependencies(frontend))
    )

    monkeypatch.setattr(
        provider_models,
        "input_sequence",
        lambda **kwargs: resolved(("sample-model", "Sample Model", "100000", "1.5", "2")),
    )
    monkeypatch.setattr(provider_models, "show_provider_models", AsyncMock())
    asyncio.run(
        provider_models.add_provider_model_flow(
            cb=object(), provider_id="sample", **dependencies(frontend)
        )
    )

    assert frontend.providers.credentials(provider_id="sample")[0]["key"] == "secret"
    model = frontend.providers.get_provider(provider_id="sample").models[0]
    assert model.model_id == "sample-model"
    assert model.context_window == 100000
    assert model.input_price == 1.5
    assert model.output_price == 2.0
