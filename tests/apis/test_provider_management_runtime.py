from types import SimpleNamespace

import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.providers import ProviderCommand
from necli.infrastructure.providers import registry
from necli.infrastructure.providers.chatgpt import auth, usage
from necli.infrastructure.providers.config import ApiConfiguration


@pytest.fixture
def provider_services(monkeypatch, tmp_path):
    """Build the same provider composition as CLI with an isolated API file."""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    settings = SimpleNamespace(get=lambda **kwargs: kwargs.get("default"))
    return create_provider_services(
        configuration=configuration,
        settings=settings,
        definitions_directory=tmp_path / "definitions",
    )


def test_management_credentials_models_and_partial_update(provider_services):
    """Exercise credential and model edits while retaining unrelated provider settings"""
    service = provider_services.providers
    service.execute(
        command=ProviderCommand(
            provider_id="team",
            action="template_create",
            values={
                "template_id": "anthropic",
                "proxy": "http://proxy.invalid",
                "extra": {"custom": "retained"},
            },
        )
    )
    service.execute(
        command=ProviderCommand(
            provider_id="team",
            action="credential_add",
            values={"api_key": "secret", "name": "Primary"},
        )
    )
    service.execute(
        command=ProviderCommand(
            provider_id="team",
            action="credential_update",
            values={"index": 0, "balance": 10, "rpm": 20, "proxy": "http://key-proxy.invalid"},
        )
    )
    service.execute(
        command=ProviderCommand(provider_id="team", action="credential_main", values={"index": 0})
    )
    service.execute(
        command=ProviderCommand(
            provider_id="team",
            action="model_add",
            values={
                "model_id": "claude-test",
                "display_name": "Claude",
                "context_window": 200000,
                "input_price": 3,
                "output_price": 15,
            },
        )
    )
    service.update_provider(
        command=ProviderCommand(
            provider_id="team", values={"name": "Renamed", "default_model": "claude-test"}
        )
    )
    view = service.get_provider(provider_id="team")
    credential = service.credentials(provider_id="team")[0]

    assert view.descriptor.id == "team"
    assert view.descriptor.name == "Renamed"
    assert view.configuration["proxy"] == "http://proxy.invalid"
    assert view.configuration["extra"]["custom"] == "retained"
    assert view.prompt_cache is True
    assert view.models[0].model_id == "claude-test"
    assert credential["balance"] == 10
    assert credential["rpm"] == 20
    assert credential["main"] is True
    assert service.resolve_model(query="Claude") == ("team", "claude-test")

    service.execute(
        command=ProviderCommand(
            provider_id="team", action="model_remove", values={"model_id": "claude-test"}
        )
    )
    service.execute(
        command=ProviderCommand(provider_id="team", action="credential_remove", values={"index": 0})
    )

    assert service.get_provider(provider_id="team").models == ()
    assert service.credentials(provider_id="team") == ()
    assert service.remove_provider(provider_id="team") is True


def test_ephemeral_credentials_are_not_persisted(provider_services):
    """Exercise an ephemeral real provider with pinned credentials and unchanged storage"""
    provider_service = provider_services.providers
    provider_service.execute(
        command=ProviderCommand(
            provider_id="temporary",
            action="ephemeral",
            values={
                "name": "Temporary",
                "base_url": "https://endpoint.invalid/v1",
                "default_model": "model",
                "models": [{"id": "model", "display_name": "Model"}],
                "api_key": "temporary-secret",
            },
        )
    )
    provider = provider_services.registry.get_provider(provider_id="temporary", model_id="model")

    assert provider._get_headers()["Authorization"] == "Bearer temporary-secret"
    assert provider._credentials_pinned is True
    assert not provider_services.registry._configuration.file.exists()
    assert (
        provider_services.registry.get_provider(provider_id="temporary", model_id="model")
        is provider
    )


def test_registered_plugin_is_selected_without_frontend_changes(provider_services):
    """Exercise exact plugin registration ahead of the compatible wire fallback"""
    provider_service = provider_services.providers

    def factory(*, definition, model_id, configuration):
        """Return the selected provider identity without performing a network request"""
        return definition.id, model_id

    from necli.infrastructure.providers.provider_plugins import ProviderPlugin

    plugin = ProviderPlugin(
        provider_types=("extension",), api_formats=(), factory=factory, auth_kind="none"
    )
    provider_services.plugins.register(plugin=plugin)
    definition = registry.ApiProviderDefinition(
        id="extension", name="Extension", type="extension", base_url="", requires_auth=False
    )
    provider_services.registry.register_ephemeral_provider(definition=definition)

    assert provider_services.plugins.get(definition=definition) is plugin
    assert (
        provider_service.get_provider(provider_id="extension").descriptor.capabilities.auth_kind
        == "none"
    )
    assert provider_services.registry.get_provider(provider_id="extension", model_id="model") == (
        "extension",
        "model",
    )


def test_oauth_template_status_and_disconnect(provider_services, monkeypatch):
    """Exercise actual OAuth status ownership and usage cleanup through management"""
    provider_service = provider_services.providers
    provider_service.execute(
        command=ProviderCommand(
            provider_id="subscription", action="template_create", values={"template_id": "chatgpt"}
        )
    )
    auth.save_chatgpt_auth(
        data={"access_token": "access", "refresh_token": "refresh", "email": "user@example.invalid"},
        provider_id="subscription",
    )
    monkeypatch.setattr(usage, "_snapshots", {"subscription": {"weekly_used_percent": 10}})

    assert provider_service.get_auth_flow(provider_id="subscription").authenticated is True
    assert (
        provider_service.get_auth_flow(provider_id="subscription").details["email"]
        == "user@example.invalid"
    )
    assert provider_service.usage(provider_id="subscription").values["weekly_used_percent"] == 10
    assert provider_service.disconnect(provider_id="subscription").authenticated is False
    assert provider_service.usage(provider_id="subscription").values == {}


def test_configuration_edit_uses_selected_wire_family(provider_services):
    """Apply an API-family edit without retaining the previous type as extra data"""
    provider_service = provider_services.providers
    provider_service.execute(
        command=ProviderCommand(
            provider_id="edited", action="template_create", values={"template_id": "compatible"}
        )
    )
    values = dict(provider_service.get_provider(provider_id="edited").configuration)
    values.pop("id")
    values.update(
        provider_type="anthropic", api_format="anthropic", base_url="https://anthropic.invalid"
    )
    view = provider_service.update_provider(
        command=ProviderCommand(provider_id="edited", values=values)
    )

    assert view.configuration["type"] == "anthropic"
    assert view.configuration["api_format"] == "anthropic"
    assert view.prompt_cache_default is True
