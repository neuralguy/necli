from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from necli.core.models.workspace import (
    AgentPreset,
    WorkspaceLease,
    WorkspaceOutcome,
    WorkspaceRequest,
)


class FileStateReader(Protocol):
    """Capture file modification times and byte sizes for execution accounting"""

    def capture(self, *, working_dir: str, paths: set[str]) -> dict[str, tuple[float, int] | None]:
        """Return modification time in seconds and size in bytes or absence per path"""


class WorkspaceProvisioner(Protocol):
    """Define workspace lease acquisition, preparation, finalization, and release"""

    def acquire(self, request: WorkspaceRequest) -> WorkspaceLease:
        """Acquires a workspace lease"""

    def prepare(
        self, *, working_directory: Path, run_id: str, count: int
    ) -> Sequence[WorkspaceLease]:
        """Prepares one lease per task index and rolls back partial setup on failure"""

    def finalize(self, *, lease: WorkspaceLease, prompt: str, failed: bool) -> WorkspaceOutcome:
        """Commits or summarizes workspace changes and cleans up the lease"""

    def release(self, lease: WorkspaceLease) -> None:
        """Releases a workspace lease"""


class AgentPresetRepository(Protocol):
    """Define agent preset access and management"""

    @property
    def directory(self) -> Path:
        """Returns the repository-owned preset directory"""

    def list(self) -> Sequence[AgentPreset]:
        """Lists available agent presets"""

    def load(self, name: str) -> AgentPreset | None:
        """Loads an agent preset by name"""

    def create(
        self, *, name: str, description: str, body: str, model: str | None = None
    ) -> AgentPreset:
        """Writes and returns a new agent preset"""

    def remove(self, *, name: str) -> bool:
        """Deletes an agent preset and reports whether it existed"""
