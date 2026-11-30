from necli.core.ports.settings import SettingsPort
from necli.infrastructure.persistence import settings_store as settings


class SettingsAdapter(SettingsPort):
    """Forward settings operations without initializing storage during construction"""

    def __init__(self, *, overrides: dict[str, object] | None = None) -> None:
        self._overrides = overrides if overrides is not None else {}

    def get(self, *, key: str, default: object = None) -> object:
        """Return a setting through the existing configuration read boundary"""
        if key in self._overrides:
            return self._overrides[key]

        return settings.get(key=key, default=default)

    def set_value(self, *, key: str, value: object) -> None:
        """Persist a setting through the existing configuration write boundary"""
        settings.set_value(key=key, value=value)
