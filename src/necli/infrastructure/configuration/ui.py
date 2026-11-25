from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from necli.infrastructure.persistence.atomic import atomic_write_json
from necli.core.ports.settings import SettingsPort

UI_NAMESPACES = (
    "display_full_blocks_compact",
    "display_full_blocks_full",
    "mascot",
    "limits",
    "paddings",
    "symbols",
    "spinner",
    "diff",
    "diff_colors",
    "tools",
    "live_stream",
    "subagent",
)


class UiSettingsAdapter(SettingsPort):
    """Persist dotted UI options in the owned UI file without constructor IO"""

    def __init__(self, *, general: SettingsPort, file: Path) -> None:
        """Store the general settings port and the owned UI file path"""
        self._general = general
        self._file = file

    def get(self, *, key: str, default: object = None) -> object:
        """Read a dotted UI option from the owned file or the general settings port"""

        if self._routes_to_ui_file(key=key):
            data = self._read_ui_data()

            if data is not None:
                return self._ui_value(data=data, key=key, default=default)

            return default

        return self._general.get(key=key, default=default)

    def set_value(self, *, key: str, value: object) -> None:
        """Persist a dotted UI option in the owned file or the general settings port"""

        if not self._routes_to_ui_file(key=key):
            self._general.set_value(key=key, value=value)
            return

        data = self._read_ui_data()
        merged: dict[str, Any] = {}

        if data is not None:
            merged = deepcopy(data)

        parts = key.split(".")
        current = merged

        for part in parts[:-1]:
            child = current.get(part)

            if not isinstance(child, dict):
                child = {}
                current[part] = child

            current = child

        current[parts[-1]] = deepcopy(value)
        atomic_write_json(path=self._file, data=merged)

    def _routes_to_ui_file(self, *, key: str) -> bool:
        """Report whether one settings key belongs to the owned UI file"""
        return key.split(".")[0] in UI_NAMESPACES

    def _read_ui_data(self) -> dict[str, Any] | None:
        """Return parsed UI file contents, None for an absent file, and raise on unreadable content"""

        if not self._file.exists():
            return None

        with self._file.open("r", encoding="utf-8") as stream:
            data = json.load(stream)

        if not isinstance(data, dict):
            raise ValueError(f"UI settings file must contain a JSON object: {self._file}")

        return data

    def _ui_value(self, *, data: dict, key: str, default: object) -> object:
        """Return one dotted value from parsed UI data"""
        current: Any = data

        for part in key.split("."):
            if not isinstance(current, dict) or part not in current:
                return default

            current = current[part]

        if isinstance(current, (dict, list, set)):
            return deepcopy(current)

        return current
