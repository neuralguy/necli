from __future__ import annotations

from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.core.ports.settings import SettingsPort


class AutoprunePolicy:
    """Resolve autoprune profiles and thresholds for one configured run."""

    PROFILES = ("all", "no_cache")

    def __init__(self, *, settings: SettingsPort) -> None:
        self._settings = settings

    def read(self, key: str, default: object = None) -> object:
        return self._settings.get(key=key, default=default)

    def enabled(self) -> bool:
        return bool(self.read("autoprune_enabled", True))

    def feature_profile(self, key: str) -> str:
        value = str(self.read(f"{key}_mode", self.read("autoprune_mode", "all"))).lower()
        return value if value in self.PROFILES else "all"

    def applies(self, key: str, capabilities: ModelCapabilities | None) -> bool:
        if not self.enabled() or capabilities is None:
            return False
        profile = self.feature_profile(key)
        return profile == "all" or capabilities.prompt_cache == PromptCacheCapability.NONE

    def profile_get(self, *, profile: str, key: str, default: object) -> object:
        if profile not in self.PROFILES:
            raise ValueError(f"unknown autoprune profile: {profile}")
        profile_key = f"autoprune_{profile}_{key.removeprefix('autoprune_')}"
        value = self.read(profile_key)
        return self.read(key, default) if value is None else value
