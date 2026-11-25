import asyncio
from types import SimpleNamespace

from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderView,
)
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.routers_menu import delete_router


class FakeSettings:
    """Store active model settings"""

    def __init__(self):
        """Initialize active router selection"""
        self.values = {"active_api": "routers", "active_api_model": "router-1"}

    def get(self, *, key, default=None):
        """Read a setting"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Write a setting"""
        self.values[key] = value


class FakeProviders:
    """Supply router and provider views"""

    def __init__(self, *, selected_router):
        """Initialize router data"""
        self.selected_router = selected_router
        self.routers_data = (
            {
                "id": "router-1",
                "name": "Main",
                "routes": [{"provider_id": "provider", "model_id": "model-a"}],
            },
            {"id": "router-2", "name": "Other", "routes": []},
        )
        self.commands = []

    def routers(self):
        """Return configured routers"""
        return tuple(router for router in self.routers_data if router["id"] != self.selected_router)

    def capabilities(self, *, provider_id):
        """Return provider capabilities"""
        return ProviderCapabilities(composite=provider_id == "routers")

    def execute(self, *, command):
        """Record a provider command"""
        self.commands.append(command)

    def get_provider(self, *, provider_id):
        """Return the route's provider view"""
        model = ModelConfigurationView(
            provider_id=provider_id,
            model_id="model-a",
            display_name="Model A",
            context_window=1000,
            input_price=0,
            output_price=0,
        )
        return ProviderView(
            descriptor=ProviderDescriptor(id=provider_id, name="Provider"),
            enabled=True,
            base_url="",
            models=(model,),
            default_model="model-a",
            streaming=True,
            prompt_cache=False,
            prompt_cache_default=False,
            authenticated=True,
            status="ready",
        )

    def list_providers(self):
        """Return provider views"""
        return (self.get_provider(provider_id="provider"),)


class FakeRuntime:
    """Record runtime model operations"""

    def __init__(self):
        """Initialize operation records"""
        self.activations = []
        self.invalidations = 0
        self.agent_run = SimpleNamespace(
            model=SimpleNamespace(provider_id="routers", model_id="router-1")
        )

    async def activate_model(self, *, provider_id, model_id, display_name=""):
        """Record model activation"""
        self.activations.append((provider_id, model_id, display_name))

    def invalidate_model(self):
        """Record runtime invalidation"""
        self.invalidations += 1


class FakeBridge:
    """Record callback and message operations"""

    async def answer_callback(self, *, callback_query, text, show_alert=False):
        """Accept a callback response"""

    async def edit_inline_message(self, *, callback_query, text, reply_markup):
        """Accept a menu update"""


class FakeDiagnostics:
    """Supply the menu state's diagnostic port"""

    def record(self, *, event, error):
        """Accept diagnostic event data"""


def _services(*, selected_router):
    """Build injected services"""
    return SimpleNamespace(
        settings=FakeSettings(),
        providers=FakeProviders(selected_router=selected_router),
        runtime=FakeRuntime(),
    )


def test_deleting_active_router_activates_first_route():
    """Check active router deletion restores its first route"""

    async def check():
        services = _services(selected_router=None)
        state = TelegramMenuState(diagnostics=FakeDiagnostics())
        localization = SimpleNamespace(t=lambda *, key, **values: key)
        services.runtime.agent_run.model.model_id = "router-1"
        await delete_router(
            cb=object(),
            router_id="router-1",
            services=services,
            bridge=FakeBridge(),
            state=state,
            localization=localization,
        )
        assert services.runtime.activations == [("provider", "model-a", "Model A")]
        assert services.settings.values["active_api"] == "provider"
        assert services.settings.values["active_api_model"] == "model-a"
        assert services.runtime.invalidations == 1
        await state.close()

    asyncio.run(check())


def test_deleting_unrelated_router_keeps_active_model():
    """Check unrelated router deletion does not switch models"""

    async def check():
        services = _services(selected_router="router-1")
        services.runtime.agent_run.model.model_id = "model-a"
        state = TelegramMenuState(diagnostics=FakeDiagnostics())
        localization = SimpleNamespace(t=lambda *, key, **values: key)
        await delete_router(
            cb=object(),
            router_id="router-2",
            services=services,
            bridge=FakeBridge(),
            state=state,
            localization=localization,
        )
        assert services.runtime.activations == []
        assert services.settings.values["active_api"] == "routers"
        assert services.settings.values["active_api_model"] == "router-1"
        assert services.runtime.invalidations == 1
        await state.close()

    asyncio.run(check())
