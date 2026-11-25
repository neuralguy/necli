from dataclasses import dataclass
from pathlib import Path


class WorkspaceSetupError(RuntimeError):
    """Describe a workspace provisioning failure carrying a caller-presentable message"""


@dataclass(frozen=True, slots=True)
class WorkspaceRequest:
    """Describe a workspace acquisition request"""

    working_directory: Path
    isolate: bool = False
    run_id: str = ""
    index: int = 0


@dataclass(frozen=True, slots=True)
class WorkspaceLease:
    """Record an acquired workspace"""

    path: Path
    branch: str = ""
    run_id: str = ""
    index: int = 0
    base_sha: str = ""
    snapshot_sha: str = ""


@dataclass(frozen=True, slots=True)
class WorkspaceOutcome:
    """Record the finalized workspace change summary"""

    commit_sha: str = ""
    commits_count: int = 0
    files_changed: tuple[str, ...] = ()
    diff_stat: str = ""
    has_changes: bool = False


@dataclass(frozen=True, slots=True)
class MergeConflict:
    """An in-progress Git merge whose conflicting paths need human/model edits."""

    directory: Path
    branch: str
    paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AgentPreset:
    """Describe a reusable agent preset"""

    name: str
    description: str
    body: str = ""
    model: str | None = None
    path: Path | None = None
    base: str = "implement"
    effort: str = "default"
    tools: tuple[str, ...] | None = None
    system: bool = False
    provider: str | None = None

@dataclass(frozen=True, slots=True)
class WorkspaceHandoff:
    """Snapshot of a project's integration pointer at the start of a swarm run."""

    base_sha: str
    previous_sha: str | None
    checkout_sha: str
    ref: str
