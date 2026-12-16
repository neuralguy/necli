from typing import Protocol


class SettingsPort(Protocol):
    """Expose configured values without exposing storage"""

    def get(self, *, key: str, default: object = None) -> object:
        """Read a configured value or the supplied default"""

    def set_value(self, *, key: str, value: object) -> None:
        """Persist one configured value"""

    def set_values(self, *, values: dict[str, object]) -> None:
        """Persist a group of related configuration values together"""
