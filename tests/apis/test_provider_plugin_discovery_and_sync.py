import asyncio

import httpx
import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.providers import ProviderCommand
from necli.infrastructure.providers import chatgpt_plugin
from necli.infrastructure.providers.chatgpt import discovery as chatgpt_discovery
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.provider_plugins import ProviderPlugin


class DefaultSettings:
    """Supply configuration defaults without a process-global settings store."""

    def get(self, *, key, default=None):
        """Return an explicitly supplied default."""
        return default


@pytest.fixture
def provider_bundle(tmp_path):
    """Create one isolated provider composition per test."""
    return create_provider_services(
        configuration=ApiConfiguration(file=tmp_path / "apis.json"),
        settings=DefaultSettings(),
        definitions_directory=tmp_path / "definitions",
    )


@pytest.fixture
def provider_service(provider_bundle):
    """Expose the neutral provider facade used by production callers."""
    return provider_bundle.providers


def test_unsupported_discovery_capability(provider_service, monkeypatch):
    """Reject unsupported built-in catalogs without advertising discovery or calling HTTP"""
    for provider_id in ("anthropic", "google"):
        provider_service.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="template_create",
                values={"template_id": provider_id},
            )
        )
        assert (
            provider_service.get_provider(
                provider_id=provider_id
            ).descriptor.capabilities.model_discovery
            is False
        )

    def unexpected_client(**kwargs):
        """Reject any attempted network call for an unsupported catalog"""
        pytest.fail(reason="Unsupported discovery reached HTTP")

    monkeypatch.setattr(httpx, "AsyncClient", unexpected_client)

    for provider_id in ("anthropic", "google"):
        with pytest.raises(expected_exception=ValueError, match="does not support model discovery"):
            provider_service.discover_models(provider_id=provider_id)


def test_registered_discovery_and_sync_hooks(provider_service, provider_bundle):
    """Run an extension catalog and its pricing and post-sync hooks without provider branches"""
    calls = []
    catalog = [
        {
            "id": "extension-model",
            "display_name": "Extension Model",
            "context_window": 90000,
            "input_price": 3.0,
            "output_price": 7.0,
        }
    ]

    async def discover(*, definition):
        """Return the provider-owned test catalog"""
        calls.append(("discovery", definition.id))
        return catalog

    def factory(*, definition, model_id):
        """Return provider identity without opening a transport"""
        return definition.id, model_id

    def prices(*, definition, model):
        """Apply the registered synchronization pricing policy"""
        calls.append(("prices", definition.id, model["id"]))
        return 1.0, 2.0

    def after_sync(*, definition, discovered):
        """Observe the persisted catalog after shared synchronization"""
        calls.append(("after_sync", definition.id, discovered[0]["id"]))

    provider_bundle.plugins.register(
        plugin=ProviderPlugin(
            provider_types=("extension",),
            api_formats=(),
            factory=factory,
            auth_kind="none",
            discovery=discover,
            sync_prices=prices,
            after_sync=after_sync,
        )
    )
    provider_service.update_provider(
        command=ProviderCommand(
            provider_id="extension-provider",
            values={"name": "Extension", "provider_type": "extension", "requires_auth": False},
        )
    )

    assert (
        provider_service.get_provider(
            provider_id="extension-provider"
        ).descriptor.capabilities.model_discovery
        is True
    )
    assert (
        provider_service.discover_models(provider_id="extension-provider")[0].model_id
        == "extension-model"
    )
    stats = provider_service.sync_models(provider_id="extension-provider", replace=True)

    assert stats == {"added": ["extension-model"], "kept": [], "removed": [], "total": 1}
    assert (
        provider_service.get_provider(provider_id="extension-provider").models[0].input_price == 1.0
    )
    assert ("after_sync", "extension-provider", "extension-model") in calls
    assert len([call for call in calls if call[0] == "discovery"]) == 2
    stats = provider_service.sync_models(provider_id="extension-provider", replace=False)

    assert stats == {"added": [], "kept": ["extension-model"], "removed": [], "total": 1}


@pytest.mark.parametrize("local", [False, True])
def test_compatible_http_catalogs(provider_service, monkeypatch, local):
    """Retrieve real compatible or Ollama HTTP responses through the owning plugin"""
    base_url = "https://catalog.invalid/v1"
    provider_id = "openai"

    if local:
        base_url = "http://localhost:11434/v1"
        provider_id = "local"

    provider_service.update_provider(
        command=ProviderCommand(
            provider_id=provider_id,
            values={"name": "Catalog", "base_url": base_url, "requires_auth": False},
        )
    )
    requests = []
    original_client = httpx.AsyncClient

    def respond(request):
        """Return a protocol-specific model catalog"""
        requests.append(request)

        if local:
            return httpx.Response(
                status_code=200,
                json={
                    "models": [
                        {
                            "name": "local-model",
                            "size": 1073741824,
                            "details": {"context_length": 32000},
                        }
                    ]
                },
            )

        return httpx.Response(
            status_code=200,
            json={
                "data": [
                    {
                        "id": "remote-model",
                        "name": "Remote",
                        "context_length": 64000,
                        "pricing": {"prompt": "0.000003", "completion": "0.000007"},
                    }
                ]
            },
        )

    class Client(original_client):
        """Use bounded HTTP responses while retaining the actual client implementation"""

        def __init__(self, **kwargs):
            """Install the isolated catalog transport"""
            kwargs["transport"] = httpx.MockTransport(handler=respond)
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    models = provider_service.discover_models(provider_id=provider_id)
    stats = provider_service.sync_models(provider_id=provider_id, replace=True)

    assert stats["total"] == 1
    assert len(requests) == 2

    if local:
        assert requests[0].url.path == "/api/tags"
        assert models[0].model_id == "local-model"
    else:
        assert requests[0].url.path == "/v1/models"
        assert models[0].input_price == 3.0
        assert provider_service.get_provider(provider_id=provider_id).models[0].input_price == 0.0


@pytest.mark.parametrize(
    ("model_id", "input_price", "output_price"),
    [
        ("gpt-6-luna", 0.1, 0.5),
        ("gpt-6-astra", 10.0, 50.0),
        ("gpt-6.1-sol", 2.0, 10.0),
        ("gpt-6.1-terra", 1.0, 5.0),
        ("unknown-model", 0.0, 0.0),
    ],
)
def test_chatgpt_sync_persists_catalog_prices(
    provider_service, monkeypatch, model_id, input_price, output_price
):
    """Replace saved zero prices through authenticated discovery and provider reload"""
    provider_service.execute(
        command=ProviderCommand(
            provider_id="subscription", action="template_create", values={"template_id": "chatgpt"}
        )
    )
    provider_service.execute(
        command=ProviderCommand(
            provider_id="subscription", action="model_add", values={"model_id": model_id}
        )
    )
    client_class = httpx.AsyncClient

    async def access(*, provider_id, force_refresh):
        """Supply authentication for the configured subscription"""
        assert provider_id == "subscription"
        return "test-token", "test-account"

    def respond(request):
        """Serve a visible model and a hidden model through the catalog endpoint"""
        assert request.url.path.endswith("/models")
        assert request.headers["Authorization"] == "Bearer test-token"
        assert request.headers["ChatGPT-Account-Id"] == "test-account"
        return httpx.Response(
            status_code=200,
            json={"models": [
                {"slug": model_id, "display_name": model_id, "visibility": "list", "context_window": 200000},
                {"slug": "hidden", "display_name": "Hidden", "visibility": "hide"},
            ]},
        )

    def client(**kwargs):
        """Exercise HTTP discovery with an isolated catalog transport"""
        return client_class(transport=httpx.MockTransport(handler=respond), **kwargs)

    monkeypatch.setattr(chatgpt_discovery, "get_chatgpt_access", access)
    monkeypatch.setattr(chatgpt_discovery.httpx, "AsyncClient", client)
    stats = provider_service.sync_models(provider_id="subscription", replace=True)
    provider = provider_service.get_provider(provider_id="subscription")

    assert stats["total"] == 1
    assert len(provider.models) == 1
    assert provider.models[0].model_id == model_id
    assert provider.models[0].input_price == input_price
    assert provider.models[0].output_price == output_price
    assert provider.models[0].context_window == 200000


def test_chatgpt_sync_repairs_default(provider_service, monkeypatch):
    """Apply subscription-owned default repair after replacement discovery"""
    provider_service.execute(
        command=ProviderCommand(
            provider_id="subscription", action="template_create", values={"template_id": "chatgpt"}
        )
    )
    provider_service.execute(
        command=ProviderCommand(
            provider_id="subscription",
            action="model_add",
            values={"model_id": "old-model", "display_name": "Old"},
        )
    )
    provider_service.update_provider(
        command=ProviderCommand(provider_id="subscription", values={"default_model": "old-model"})
    )

    async def fetch(**kwargs):
        """Supply a bounded subscription discovery response"""
        return [
            {
                "id": "new-model",
                "display_name": "New",
                "context_window": 100000,
                "input_price": 0.0,
                "output_price": 0.0,
            }
        ]

    monkeypatch.setattr(chatgpt_discovery, "_fetch_chatgpt", fetch)
    stats = provider_service.sync_models(provider_id="subscription", replace=True)

    assert stats == {"added": ["new-model"], "kept": [], "removed": ["old-model"], "total": 1}
    assert provider_service.get_provider(provider_id="subscription").default_model == "new-model"


@pytest.mark.asyncio
async def test_discovery_from_running_event_loop(provider_service, provider_bundle):
    """Execute a plugin catalog without nesting the caller event loop"""

    async def discover(*, definition):
        """Return a catalog after yielding in the discovery worker loop"""
        await asyncio.sleep(delay=0)
        return [
            {
                "id": definition.id,
                "display_name": "Async",
                "context_window": 1000,
                "input_price": 0.0,
                "output_price": 0.0,
            }
        ]

    def factory(*, definition, model_id):
        """Return test transport identity"""
        return definition.id, model_id

    provider_bundle.plugins.register(
        plugin=ProviderPlugin(
            provider_types=("async-extension",), api_formats=(), factory=factory, discovery=discover
        )
    )
    provider_service.update_provider(
        command=ProviderCommand(
            provider_id="async-extension",
            values={"provider_type": "async-extension", "requires_auth": False},
        )
    )

    assert (
        provider_service.discover_models(provider_id="async-extension")[0].model_id
        == "async-extension"
    )


def test_chatgpt_hooks_are_composition_scoped(tmp_path, monkeypatch):
    """Synchronizing one subscription must not edit another provider configuration."""
    first_config = ApiConfiguration(file=tmp_path / "first.json")
    second_config = ApiConfiguration(file=tmp_path / "second.json")
    first = create_provider_services(
        configuration=first_config, settings=DefaultSettings(), definitions_directory=tmp_path / "defs"
    )
    second = create_provider_services(
        configuration=second_config,
        settings=DefaultSettings(),
        definitions_directory=tmp_path / "defs",
    )

    for bundle in (first, second):
        bundle.providers.execute(
            command=ProviderCommand(
                provider_id="subscription",
                action="template_create",
                values={"template_id": "chatgpt"},
            )
        )
        bundle.providers.execute(
            command=ProviderCommand(
                provider_id="subscription",
                action="model_add",
                values={"model_id": "old-model", "display_name": "Old"},
            )
        )
        bundle.providers.update_provider(
            command=ProviderCommand(
                provider_id="subscription", values={"default_model": "old-model"}
            )
        )

    async def fetch(**kwargs):
        """Return a fixed catalog for both isolated compositions."""
        return [
            {
                "id": "new-model",
                "display_name": "New",
                "context_window": 100000,
                "input_price": 0.0,
                "output_price": 0.0,
            }
        ]

    monkeypatch.setattr(chatgpt_discovery, "_fetch_chatgpt", fetch)
    first.providers.sync_models(provider_id="subscription", replace=True)
    assert first.providers.get_provider(provider_id="subscription").default_model == "new-model"
    assert second.providers.get_provider(provider_id="subscription").default_model == "old-model"
    assert {
        model.model_id for model in second.providers.get_provider(provider_id="subscription").models
    } == {"old-model"}


@pytest.mark.asyncio
async def test_chatgpt_usage_hooks_receive_own_configuration(provider_bundle, monkeypatch):
    """Refresh and scheduled refresh both resolve the current composition's proxy."""
    service = provider_bundle.providers
    service.execute(
        command=ProviderCommand(
            provider_id="subscription", action="template_create", values={"template_id": "chatgpt"}
        )
    )
    service.update_provider(
        command=ProviderCommand(
            provider_id="subscription", values={"proxy": "http://local.proxy.invalid:8080"}
        )
    )
    seen = []
    completed = asyncio.Event()

    async def refresh(*, provider_id, force, proxy):
        """Capture the owning configuration instead of calling subscription HTTP"""
        assert provider_id == "subscription"
        seen.append((force, proxy))
        completed.set()
        return {}

    monkeypatch.setattr(chatgpt_plugin, "refresh_chatgpt_usage", refresh)
    await service.refresh_usage(provider_id="subscription", force=True)
    assert seen == [(True, "http://local.proxy.invalid:8080")]

    completed.clear()
    service.schedule_usage_refresh(provider_id="subscription", force=False)
    await asyncio.wait_for(completed.wait(), timeout=1.0)
    assert seen == [
        (True, "http://local.proxy.invalid:8080"),
        (False, "http://local.proxy.invalid:8080"),
    ]
