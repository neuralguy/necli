from __future__ import annotations

from copy import deepcopy

from necli.core.ports.settings import SettingsPort
from necli.infrastructure.persistence import settings_store as settings


def _invocation_setting(*, key: str) -> bool:
    """Identify user preferences owned by one running invocation"""
    return key in (
        "active_api", "active_api_model", "model", "active_user_prompt", "user_prompt_enabled",
        "temperature", "max_tokens", "reasoning_effort", "pro", "fast", "thinking", "stream_idle_timeout",
        "disabled_tools", "background_autoresume",
        "notifications_enabled", "language", "keybinds",
        "telegram_enabled", "telegram_silent_mode", "telegram_silent_tool_dump", "telegram_show_thinking",
        "telegram_assistant_header", "telegram_tool_io", "telegram_approve",
    ) or key.startswith(("autoprune_", "helper_", "image_", "mentor_"))


class SettingsAdapter(SettingsPort):
    """Read shared settings and keep active preferences separate from saved defaults"""

    def __init__(self, *, overrides: dict[str, object] | None = None) -> None:
        """Bind optional command-line overrides without performing I/O"""
        self._overrides: dict[str, object] = {}

        if overrides is not None:
            self._overrides = overrides

        self._active: dict[str, object] | None = None

    @classmethod
    def for_invocation(cls, *, overrides: dict[str, object] | None = None) -> SettingsAdapter:
        """Start a runtime with its own preferences from the last saved defaults"""
        adapter = cls(overrides=overrides)
        adapter._active = {key: value for key, value in settings.snapshot().items() if _invocation_setting(key=key)}
        return adapter

    def get(self, *, key: str, default: object = None) -> object:
        """Read request overrides, active preferences or shared configuration"""
        if key in self._overrides:
            return deepcopy(self._overrides[key])

        if self._active is not None and _invocation_setting(key=key):
            return settings.read_value(data=self._active, key=key, default=default)

        return settings.get(key=key, default=default)

    def set_value(self, *, key: str, value: object) -> None:
        """Update the current preference and the default for later invocations"""
        if self._active is None:
            settings.set_value(key=key, value=value)
            return

        self.set_values(values={key: value})

    def set_values(self, *, values: dict[str, object]) -> None:
        """Commit related settings as one update to saved and active preferences"""
        if settings.set_values(values=values) and self._active is not None:
            self._active.update({key: deepcopy(value) for key, value in values.items() if _invocation_setting(key=key)})
