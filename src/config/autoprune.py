"""Select autoprune feature profiles and read their settings

Constants:
    PROFILES: Lists the supported profile identifiers used by autoprune features

Classes:
    CacheAwareProvider: Defines the provider cache capability required for profile selection
        _uses_anthropic_cache_control: Reports whether requests use provider cache controls

Functions:
    enabled: Reports whether autoprune is globally enabled
    feature_profile: Returns the configured provider profile for one feature
    profile_key: Builds a profile-specific setting key
    profile_get: Reads a profile setting with legacy shared-setting migration
    feature_applies_to_llm: Reports whether an autoprune feature applies to a provider
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from config import settings as _settings

T = TypeVar("T")

PROFILES = ("all", "no_cache")


class CacheAwareProvider(Protocol):
    """Define the provider cache capability required for profile selection"""

    def _uses_anthropic_cache_control(self) -> bool:
        """Report whether requests use provider cache controls"""
        ...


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


def feature_applies_to_llm(key: str, llm: CacheAwareProvider | None) -> bool:
    """Report whether an autoprune feature applies to a provider"""

    if not enabled() or llm is None:
        return False

    if feature_profile(key=key) == "all":
        return True

    return not llm._uses_anthropic_cache_control()
