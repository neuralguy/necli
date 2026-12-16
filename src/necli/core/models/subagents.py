from dataclasses import dataclass, field

from necli.core.models.workspace import AgentPreset


@dataclass(slots=True)
class SubagentTask:
    """Describe the request, execution settings, and dependencies of one subagent task"""

    prompt: str
    role: str
    model: str | None = "default"
    provider: str | None = "default"
    preset: str | None = None
    preset_snapshot: AgentPreset | None = None
    depends_on: list[int] = field(default_factory=list)
    phase: str | None = None
    label: str | None = None
    model_route: str | None = None
    include_dependency_context: bool = False
    acceptance: list[str] = field(default_factory=list)
    phase_index: int = 0
    brief: str = ""
    effort: str = "default"
    code: bool = False
    schema: dict[str, object] | bool | None = None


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
    status: str = "ok"  # ok | failed | error | skipped
    changed_ranges: dict[str, tuple[str, ...]] = field(default_factory=dict)
    tokens: int = 0
    verdict: str | None = None
    criterion_results: dict[str, str] = field(default_factory=dict)
    output: object = None
