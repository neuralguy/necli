from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from necli.core.models.primitives import JsonValue


class HookPort(Protocol):
    """Defines execution of named hooks"""

    def run(
        self,
        event: str,
        payload: Mapping[str, JsonValue],
        working_directory: Path,
    ) -> Mapping[str, JsonValue]:
        """Runs a hook for an event"""
