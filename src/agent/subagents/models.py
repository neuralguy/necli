"""Defines value objects exchanged by subagent orchestration.

Classes:
    SubagentTask - Describes a task submitted to the subagent scheduler
    SubagentResult - Records the completed outcome and workspace metadata for a subagent task
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class SubagentTask:
    """Describe the request, execution settings, and dependencies of one subagent task"""

    prompt: str
    role: str
    model: str | None = None
    preset: str | None = None
    depends_on: list[int] = field(default_factory=list)
    phase: str | None = None
    label: str | None = None
    model_route: str | None = None


@dataclass(slots=True)
class SubagentResult:
    """Record one subagent task outcome, execution metrics, and workspace metadata"""

    task_index: int
    response: str
    iterations: int = 0
    elapsed: float = 0.0
    error: str | None = None
    model_label: str = ""
    phase: str = ""
    label: str = ""
    branch: str | None = None
    worktree_path: str | None = None
    commit_sha: str | None = None
    commits_count: int = 0
    files_changed: list[str] = field(default_factory=list)
    diff_stat: str = ""
    has_changes: bool = False
