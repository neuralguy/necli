from pathlib import Path
from typing import Protocol

from necli.core.models.memory import MemoryFile


class MemoryRepository(Protocol):
    """Define persistent memory path resolution and file CRUD"""

    def path(self, *, name: str, working_dir: str | None = None, scope: str = "project") -> Path:
        """Resolves a normalized memory name inside its selected scope"""

    def scan(self, *, working_dir: str | None = None, scope: str = "project") -> list[MemoryFile]:
        """Reads memories from the selected project, global, or combined scope"""

    def read(self, *, path: Path) -> MemoryFile | None:
        """Reads and parses one memory file"""

    def write(
        self,
        *,
        name: str,
        body: str,
        mtype: str = "project",
        timestamp: str = "",
        working_dir: str | None = None,
        scope: str = "project",
    ) -> MemoryFile:
        """Creates or replaces one memory file while preserving its creation time"""

    def delete(self, *, path: Path) -> MemoryFile | None:
        """Deletes one memory file and returns its last readable state"""
