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


@dataclass(frozen=True, slots=True)
class WorkspaceOutcome:
    """Record the finalized workspace change summary"""

    commit_sha: str = ""
    commits_count: int = 0
    files_changed: tuple[str, ...] = ()
    diff_stat: str = ""
    has_changes: bool = False


@dataclass(frozen=True, slots=True)
class AgentPreset:
    """Describe a reusable agent preset"""

    name: str
    description: str
    body: str = ""
    model: str | None = None
    path: Path | None = None
