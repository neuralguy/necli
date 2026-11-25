from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.core.models.providers import ProviderCapabilities, ProviderDescriptor, UsageSnapshot
from necli.interfaces.cli.commands import git_status


@pytest.mark.usefixtures("bound_ui_settings")
@pytest.mark.parametrize("width", [80, 240])
@pytest.mark.parametrize("subscription", ["none", "authenticated", "disconnected"])
@pytest.mark.parametrize(
    ("provider_id", "model_name", "expected_header"),
    [
        ("routers", "Fast route", "[Fast route · 12.5$]"),
        ("routers", "routers custom", "[routers custom · 12.5$]"),
        ("custom", "Fast route", "[custom · Fast route · 12.5$]"),
        ("", "Fast route", "[Fast route]"),
    ],
)
def test_status_header_router_name_without_provider_prefix(
    monkeypatch, width, subscription, provider_id, model_name, expected_header,
):
    """Omit the virtual router prefix while preserving names and ordinary providers"""
    monkeypatch.setattr(target=git_status, name="_git_section", value=lambda **kwargs: "")
    monkeypatch.setattr(
        target=git_status.shutil,
        name="get_terminal_size",
        value=lambda **kwargs: SimpleNamespace(columns=width),
    )
    values = {
        "active_api": provider_id,
        "active_api_model": "model-id",
        "symbols.separator": " · ",
        "symbols.status_prefix": "",
    }
    provider = SimpleNamespace(
        models=(SimpleNamespace(model_id="model-id", context_window=8192),),
        descriptor=ProviderDescriptor(
            id=provider_id,
            name=provider_id,
            capabilities=ProviderCapabilities(composite=provider_id == "routers"),
        ),
        authenticated=False,
    )
    providers = Mock()
    providers.get_provider.return_value = provider
    providers.routers.return_value = ({
        "id": "model-id",
        "routes": [
            {"provider_id": "chatgpt", "model_id": "gpt-one"},
            {"provider_id": "chatgpt", "model_id": "gpt-two"},
        ],
    },)

    if subscription != "none" and provider_id == "routers":
        child = SimpleNamespace(
            descriptor=ProviderDescriptor(
                id="chatgpt", name="ChatGPT",
                capabilities=ProviderCapabilities(usage_reporting=True),
            ),
            authenticated=subscription == "authenticated",
        )
        providers.get_provider.side_effect = [provider, child]

        if subscription == "authenticated":
            expected_header = f"[{model_name} · 80%-5h|45%-1w]"

    providers.execute.return_value = 12.5
    providers.usage.return_value = UsageSnapshot(
        provider_id=provider_id, values={
            "balance": 12.5, "five_hour_remaining_percent": 80, "remaining_percent": 45,
        },
    )
    state = SimpleNamespace(
        session=SimpleNamespace(
            message_count=0, input_tokens=0, output_tokens=0, cache_read_tokens=0,
            subagent_input_tokens=0, subagent_output_tokens=0, subagent_cache_read_tokens=0,
            context_tokens=100, total_cost=0.0, subagent_cost=0.0,
        ),
        cur_model=model_name,
        mascot_hooks=None,
        workdir="/tmp",
        frontend_services=SimpleNamespace(
            settings=SimpleNamespace(get=lambda *, key, default=None: values.get(key, default)),
            providers=providers,
            diagnostics=Mock(),
        ),
    )

    assert git_status.build_status_line(state=state).startswith(f"{expected_header} · [")

    if provider_id == "routers" and subscription == "authenticated":
        providers.execute.assert_not_called()
        providers.usage.assert_called_once_with(provider_id="chatgpt")
    elif provider_id == "routers":
        providers.execute.assert_called_once()
        assert providers.execute.call_args.kwargs["command"].action == "router_balance"
        providers.usage.assert_not_called()
    elif provider_id:
        providers.execute.assert_not_called()
        providers.usage.assert_called_once_with(provider_id=provider_id)
    else:
        providers.get_provider.assert_not_called()
        providers.execute.assert_not_called()
        providers.usage.assert_not_called()
