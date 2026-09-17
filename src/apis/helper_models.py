"""Route helper actions and image understanding to configured models

Classes:
    ModelRoute - Identifies one provider and model pair

Functions:
    configured_route - Returns one valid configured helper or image route
    effective_route - Returns a configured route or the supplied main model route
    action_uses_helper - Reports whether one action uses the LLM helper
    effective_action_route - Resolves the selected model route for one action
    image_mode - Returns when the image helper handles attached images
    set_route - Persists one explicit helper or image route
    clear_route - Clears one explicit route
    route_label - Returns the display label for one configured route
"""

from __future__ import annotations

from dataclasses import dataclass

import config
from apis.registry import get_definition


@dataclass(frozen=True)
class ModelRoute:
    """Identify one provider and model pair"""

    provider_id: str
    model_id: str


def configured_route(kind: str) -> ModelRoute | None:
    """Return a valid configured route or none when it cannot be used"""
    provider_id = str(config.get(key=f"{kind}_provider", default="") or "").strip()
    model_id = str(config.get(key=f"{kind}_model", default="") or "").strip()
    if not provider_id or not model_id:
        return None
    definition = get_definition(provider_id)
    if definition is None or not definition.enabled:
        return None
    if not any(model.id == model_id for model in definition.models):
        return None
    return ModelRoute(provider_id=provider_id, model_id=model_id)


def effective_route(kind: str, main_provider: str, main_model: str) -> ModelRoute:
    """Return the configured route or the supplied main model route"""
    route = configured_route(kind=kind)

    if route is not None:
        return route

    return ModelRoute(provider_id=main_provider, model_id=main_model)


def action_uses_helper(action: str) -> bool:
    """Report whether one configurable action uses the LLM helper route"""
    return bool(config.get(key=f"helper_{action}", default=False))


def effective_action_route(
    action: str,
    main_provider: str,
    main_model: str,
) -> ModelRoute:
    """Return the selected helper or main route for one configurable action"""
    if action_uses_helper(action=action):
        return effective_route(
            kind="helper",
            main_provider=main_provider,
            main_model=main_model,
        )

    return ModelRoute(provider_id=main_provider, model_id=main_model)


def image_mode() -> str:
    """Return whether the image helper handles all images or fallback only"""
    return str(config.get(key="image_model_mode", default="fallback"))


def set_route(kind: str, provider_id: str, model_id: str) -> None:
    """Persist one explicit helper or image model route"""
    config.set_value(key=f"{kind}_provider", value=provider_id)
    config.set_value(key=f"{kind}_model", value=model_id)


def clear_route(kind: str) -> None:
    """Clear one explicit route so the main model is used instead"""
    set_route(kind=kind, provider_id="", model_id="")


def route_label(kind: str) -> str:
    """Return the display label for one valid configured route"""
    route = configured_route(kind=kind)
    if route is None:
        return ""
    definition = get_definition(route.provider_id)
    if definition is None:
        return ""
    model = definition.get_model_info(model_id=route.model_id)

    if model is not None:
        model_name = model.display_name
    else:
        model_name = route.model_id

    return f"{definition.name} / {model_name}"
