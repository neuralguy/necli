from __future__ import annotations

from typing import TypeVar

from necli.core.models.providers import ModelCapabilities
from necli.infrastructure.persistence import settings_store as _settings

T = TypeVar("T")

PROFILES = ("all", "no_cache")


def enabled() -> bool:
    """Report whether the autoprune master switch is enabled"""
    return bool(_settings.get(key="autoprune_enabled", default=True))


def feature_profile(key: str) -> str:
    """Return the configured provider profile for one autoprune feature"""
    profile = str(
        _settings.get(
            key=f"{key}_mode",
            default=_settings.get(key="autoprune_mode", default="all"),
        )
    ).lower()

    if profile in PROFILES:
        return profile

    return "all"


def profile_key(profile: str, key: str) -> str:
    """Build the stored setting key for one autoprune profile"""

    if profile not in PROFILES:
        raise ValueError(f"unknown autoprune profile: {profile}")

    return f"autoprune_{profile}_{key.removeprefix('autoprune_')}"


def profile_get(profile: str, key: str, default: T) -> T:
    """Read a profile value with a lazy fallback to the legacy shared key"""
    specific_key = profile_key(profile=profile, key=key)
    specific = _settings.get(key=specific_key)

    if specific is None:
        return _settings.get(key=key, default=default)

    return _settings.get(key=specific_key, default=default)


def profile_applies_to_model(key: str, capabilities: ModelCapabilities | None) -> bool:
    """Report whether an autoprune feature applies to a model"""

    if not enabled() or capabilities is None:
        return False

    if feature_profile(key=key) == "all":
        return True

    return capabilities.prompt_cache.value == "none"
