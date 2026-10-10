from dataclasses import dataclass
from typing import Any

from necli.core.ports.providers import ProviderAdminPort


@dataclass(frozen=True)
class ModelRoute:
    """Identify one provider and model pair"""

    provider_id: str
    model_id: str


class ModelRouteResolver:
    """Resolve model routes through injected settings and provider administration"""

    def __init__(self, settings: Any, providers: ProviderAdminPort) -> None:
        """Create a resolver with injected settings and provider administration"""
        self._settings = settings
        self._providers = providers

    def configured_route(self, kind: str) -> ModelRoute | None:
        """Return a valid configured route"""
        provider_id = str(self._settings.get(key=f"{kind}_provider", default="") or "").strip()
        model_id = str(self._settings.get(key=f"{kind}_model", default="") or "").strip()

        if not provider_id or not model_id:
            return None

        provider = self._providers.get_provider(provider_id=provider_id)

        if (
            provider is None
            or not provider.enabled
            or not any(model.model_id == model_id for model in provider.models)
        ):
            return None

        return ModelRoute(provider_id=provider_id, model_id=model_id)

    def effective_route(self, kind: str, main_provider: str, main_model: str) -> ModelRoute:
        """Return the configured route or main model route"""
        route = self.configured_route(kind=kind)

        if route is not None:
            return route

        return ModelRoute(provider_id=main_provider, model_id=main_model)

    def action_uses_helper(self, action: str) -> bool:
        """Report whether an action uses the helper model"""
        return bool(self._settings.get(key=f"helper_{action}", default=False))

    def effective_action_route(
        self, action: str, main_provider: str, main_model: str
    ) -> ModelRoute:
        """Resolve the selected model route for an action"""
        if self.action_uses_helper(action=action):
            return self.effective_route(
                kind="helper", main_provider=main_provider, main_model=main_model
            )

        return ModelRoute(provider_id=main_provider, model_id=main_model)

    def image_mode(self) -> str:
        """Return image helper handling mode"""
        return str(self._settings.get(key="image_model_mode", default="fallback"))

    def set_route(self, kind: str, provider_id: str, model_id: str) -> None:
        """Persist an explicit helper or image route"""
        self._settings.set_value(key=f"{kind}_provider", value=provider_id)
        self._settings.set_value(key=f"{kind}_model", value=model_id)

    def clear_route(self, kind: str) -> None:
        """Clear an explicit route"""
        self.set_route(kind=kind, provider_id="", model_id="")

    def route_label(self, kind: str) -> str:
        """Return the display label for a valid route"""
        route = self.configured_route(kind=kind)

        if route is None:
            return ""

        provider = self._providers.get_provider(provider_id=route.provider_id)

        if provider is None:
            return ""

        for model in provider.models:
            if model.model_id == route.model_id:
                return f"{provider.descriptor.name} / {model.display_name}"

        return f"{provider.descriptor.name} / {route.model_id}"
