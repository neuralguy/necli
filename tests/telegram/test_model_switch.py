from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderTemplate,
)
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram import models_menu, providers, status


class Settings:
    """Persist only values belonging to this frontend invocation."""

    def __init__(self, **values):
        self.values = dict(values)

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


def loc(*, key, **kwargs):
    return f"{key}:{kwargs.get('name', '')}"


@pytest.mark.parametrize(
    "raw,family",
    [
        ("openai", "openai"),
        (" OpenAI-compatible ", "openai"),
        ("anthropic", "anthropic"),
        ("ANTHROPIC", "anthropic"),
    ],
)
def test_provider_format_selection_accepts_api_keys_and_rejects_oauth(raw, family):
    """Provider templates come from this service, not a global registry."""
    allowed = [
        ProviderTemplate(
            id="openai",
            name="OpenAI-compatible",
            provider_type="openai",
            api_format="openai",
            format_label_key="fmt_openai",
            capabilities=ProviderCapabilities(auth_kind="api_key"),
        ),
        ProviderTemplate(
            id="anthropic",
            name="Anthropic",
            provider_type="anthropic",
            api_format="anthropic",
            format_label_key="fmt_anthropic",
            capabilities=ProviderCapabilities(auth_kind="api_key"),
        ),
        ProviderTemplate(
            id="chatgpt",
            name="ChatGPT OAuth",
            provider_type="chatgpt",
            api_format="openai",
            format_label_key="",
            capabilities=ProviderCapabilities(auth_kind="oauth"),
        ),
    ]
    service = SimpleNamespace(templates=lambda: tuple(allowed))
    found = providers._template_for_input(raw=raw, providers=service)
    assert isinstance(found, ProviderTemplate)
    assert found.api_format == family
    assert found.capabilities.auth_kind == "api_key"
    assert providers._template_for_input(raw="ChatGPT OAuth", providers=service) is None
    assert providers._template_for_input(raw="unsupported", providers=service) is None


@pytest.mark.parametrize("open_failure", [False, True])
def test_model_selection_persists_only_after_activation_succeeds(monkeypatch, open_failure):
    """Telegram delegates conversation activation, persisting only on success."""
    settings = Settings(active_api="old-provider", active_api_model="old-model")
    model = ModelConfigurationView(
        provider_id="sample",
        model_id="native-model",
        display_name="Friendly Model",
        context_window=32000,
        input_price=1.0,
        output_price=2.0,
    )

    async def activate_model(*, provider_id, model_id, display_name):
        assert (provider_id, model_id, display_name) == ("sample", "native-model", "Friendly Model")
        if open_failure:
            raise RuntimeError("gateway unavailable")

    services = SimpleNamespace(
        runtime=SimpleNamespace(activate_model=AsyncMock(side_effect=activate_model)),
        settings=settings,
    )
    bridge = SimpleNamespace(answer_callback=AsyncMock())
    state = SimpleNamespace(model_entries=[("sample", model)], diagnostics=Mock())
    show_models = AsyncMock()
    monkeypatch.setattr(models_menu, "show_models", show_models)
    asyncio.run(
        models_menu.select_model(
            cb=object(),
            index=0,
            services=services,
            bridge=bridge,
            state=state,
            localization=SimpleNamespace(t=loc),
        )
    )
    services.runtime.activate_model.assert_awaited_once()
    if open_failure:
        assert settings.values == {"active_api": "old-provider", "active_api_model": "old-model"}
        assert bridge.answer_callback.await_args.kwargs["show_alert"] is True
        assert "gateway unavailable" in bridge.answer_callback.await_args.kwargs["text"]
        state.diagnostics.record.assert_called_once()
        show_models.assert_not_awaited()
    else:
        assert settings.values == {"active_api": "sample", "active_api_model": "native-model"}
        show_models.assert_awaited_once()
        state.diagnostics.record.assert_not_called()


def test_model_selection_rejects_stale_index():
    """A stale selector cannot mutate provider state or activate a conversation."""
    services = SimpleNamespace(
        runtime=SimpleNamespace(activate_model=AsyncMock()), settings=Settings()
    )
    bridge = SimpleNamespace(answer_callback=AsyncMock())
    state = SimpleNamespace(model_entries=[], diagnostics=Mock())
    asyncio.run(
        models_menu.select_model(
            cb=object(),
            index=99,
            services=services,
            bridge=bridge,
            state=state,
            localization=SimpleNamespace(t=loc),
        )
    )
    services.runtime.activate_model.assert_not_awaited()
    assert services.settings.values == {}
    assert bridge.answer_callback.await_args.kwargs["show_alert"] is True


@pytest.mark.parametrize(
    ("active_router", "expected"),
    [("first-router", "12.5"), ("second-router", "80")],
)
def test_status_balance_uses_active_router(active_router, expected):
    """Balance lookups use the selected route rather than another run's route."""
    provider = SimpleNamespace(
        descriptor=ProviderDescriptor(
            id="routers", name="Router", capabilities=ProviderCapabilities(composite=True)
        ),
        models=(),
    )
    provider_service = SimpleNamespace(
        get_provider=lambda *, provider_id: provider if provider_id == "routers" else None,
        execute=Mock(
            side_effect=lambda *, command: {"first-router": 12.5, "second-router": 80.0}[
                command.provider_id
            ]
        ),
    )
    session = SimpleNamespace(context_tokens=150, message_count=0, total_cost=0, messages=[])
    runtime = SimpleNamespace(
        session=session,
        agent_run=SimpleNamespace(
            model=SimpleNamespace(provider_id="routers", model_id=active_router)
        ),
        mode="agent",
        model_label="router model",
        working_directory="/tmp/work",
    )
    services = SimpleNamespace(runtime=runtime, providers=provider_service)
    result = status.format_status(
        services=services,
        bridge=SimpleNamespace(agent_busy=False),
        projection=SimpleNamespace(working=None),
        localization=Localization(settings=Settings()),
    )
    assert [line for line in result.splitlines() if line.startswith("<b>Balance:")] == [
        f"<b>Balance:</b> {expected}$",
    ]
    assert provider_service.execute.call_args.kwargs["command"].provider_id == active_router
