from dataclasses import FrozenInstanceError

import pytest

from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.infrastructure.configuration.autoprune import profile_applies_to_model
from necli.infrastructure.persistence import settings_store as settings
from necli.infrastructure.providers.base import BaseProvider


@pytest.mark.parametrize("enabled", [False, True])
def test_base_provider_reports_explicit_prompt_cache(enabled: bool) -> None:
    """Assert enabled cache policy is exposed as an explicit capability"""
    provider = BaseProvider()
    provider._prompt_cache_enabled = enabled
    expected = PromptCacheCapability.NONE

    if enabled:
        expected = PromptCacheCapability.EXPLICIT

    assert provider.model_capabilities == ModelCapabilities(prompt_cache=expected)

    with pytest.raises(expected_exception=FrozenInstanceError):
        provider.model_capabilities.prompt_cache = PromptCacheCapability.NONE


@pytest.mark.parametrize(
    "enabled,profile", [(True, "all"), (True, "no_cache"), (False, "all"), (False, "no_cache")]
)
def test_autoprune_profile_respects_prompt_cache_capability(
    monkeypatch, enabled: bool, profile: str
) -> None:
    """Assert cache profile selection reads only immutable model capabilities"""
    monkeypatch.setattr(
        settings,
        "get",
        lambda *, key, default=None: {"autoprune_enabled": enabled, "example_mode": profile}.get(
            key, default
        ),
    )

    assert (
        profile_applies_to_model(
            key="example",
            capabilities=ModelCapabilities(prompt_cache=PromptCacheCapability.NONE),
        )
        is enabled
    )
    assert profile_applies_to_model(
        key="example",
        capabilities=ModelCapabilities(prompt_cache=PromptCacheCapability.EXPLICIT),
    ) is (enabled and profile == "all")
    assert not profile_applies_to_model(key="example", capabilities=None)
