from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from necli.core.models.workspace import (
    AgentPreset,
    MergeConflict,
    WorkspaceHandoff,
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

    def resolve_handoff(self, *, working_directory: Path, start_from: str = "latest", require_existing: bool = False) -> WorkspaceHandoff:
        """Return execution base and the currently published integration revision."""

    def publish_handoff(self, *, working_directory: Path, lease: WorkspaceLease,
                        handoff: WorkspaceHandoff) -> str:
        """Atomically publish a verified integration commit (compare-and-swap)."""

    def prepare(self, *, working_directory: Path, run_id: str, count: int,
                base_sha: str | None = None) -> Sequence[WorkspaceLease]:
        """Prepares one lease per task index and rolls back partial setup on failure"""

    def create_integration(self, *, working_directory: Path, run_id: str, slot: int,
                           base_sha: str | None = None) -> WorkspaceLease:
        """Create a dedicated integration branch/worktree, never in the user checkout."""

    def has_snapshot(self, *, working_directory: Path, base_sha: str, snapshot_sha: str) -> bool:
        """Check whether a previously recorded commit still descends from the execution base"""

    def create_integration_review(self, *, source: WorkspaceLease, slot: int) -> WorkspaceLease:
        """Create an independent disposable review tree at the integrated commit."""

    def validate_integration(self, *, lease: WorkspaceLease, predecessors: Sequence[WorkspaceLease]) -> None:
        """Require all predecessors in committed history and no pending conflict."""

    def inherit(self, *, lease: WorkspaceLease, predecessors: Sequence[WorkspaceLease]) -> WorkspaceLease:
        """Rebase an untouched task worktree onto completed predecessor branches."""

    def has_uncommitted_changes(self, *, lease: WorkspaceLease) -> bool:
        """Detect writes in a retained worktree, excluding runtime-only symlinks."""

    def checkpoint(self, *, lease: WorkspaceLease, prompt: str, failed: bool) -> WorkspaceOutcome:
        """Commit successful or partially completed work without removing its worktree."""

    def merge_into_working_branch(self, *, working_directory: Path, leases: Sequence[WorkspaceLease]) -> str:
        """Integrate completed implementation branches, or report a safe merge failure."""

    def begin_merge(self, *, directory: Path, branch: str) -> MergeConflict | None:
        """Merge branch, leaving real conflicts open for model-assisted resolution."""

    def complete_merge(self, *, conflict: MergeConflict) -> None:
        """Validate edited conflict paths and finish the in-progress merge."""

    def abort_merge(self, *, conflict: MergeConflict) -> None:
        """Revert only the incomplete merge and keep earlier merged commits."""

    def changed_ranges(self, *, lease: WorkspaceLease) -> dict[str, tuple[str, ...]]:
        """Report changed lines in the task workspace, relative to its starting revision."""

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

    def create(self, *, name: str, description: str, body: str, model: str | None = None, provider: str | None = None, base: str = "implement", effort: str = "default", tools: tuple[str, ...] | None = None) -> AgentPreset:
        """Writes and returns a new agent preset"""

    def configure(self, *, name: str, model: str | None, effort: str, tools: tuple[str, ...] | None, provider: str | None = None) -> AgentPreset:
        """Persist execution settings without changing role instructions"""

    def remove(self, *, name: str) -> bool:
        """Deletes a user preset and reports whether it existed"""
