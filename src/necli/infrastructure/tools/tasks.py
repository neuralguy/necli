import json
import time
from dataclasses import asdict

from necli.application.agent.subagents.activity import SubagentActivity
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.background import BackgroundProcessControl
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


class TasksTool:
    """Inspect background processes and session-owned delegation activity"""

    def __init__(self, *, background: BackgroundProcessControl, subagents: SubagentActivity) -> None:
        """Store the existing process owner and delegation projection"""
        self.background = background
        self.subagents = subagents

    def execute(self, *, call: ToolCall) -> ToolResult:
        """Return matching job and run facts without consuming notifications"""
        identifier = call.args.get("id")
        include_finished = call.args.get("include_finished", False)
        now = time.time()
        jobs = []

        for snapshot in self.background.snapshots():
            if not snapshot.visible or (identifier is not None and snapshot.id != identifier):
                continue

            if identifier is None and not include_finished and snapshot.status != "running":
                continue

            job = asdict(obj=snapshot)
            end = snapshot.finished_at

            if snapshot.status == "running":
                end = now

            job["elapsed_seconds"] = max(0.0, end - snapshot.started_at)
            jobs.append(job)

        runs = []

        for run in self.subagents.snapshots():
            if identifier is not None and run["id"] != identifier:
                continue

            if identifier is None and not include_finished and run["status"] != "running":
                continue

            end = run["finished_at"]

            if end is None:
                end = now

            run["elapsed_seconds"] = max(0.0, end - run["started_at"])
            runs.append(run)

        if identifier is not None and not jobs and not runs:
            return ToolResult(name="tasks", status="error", output=f"Task or subagent run '{identifier}' was not found", exit_code=1, command=call.command)

        data = dict(shell_jobs=jobs, subagent_runs=runs)
        return ToolResult(name="tasks", status="ok", output=json.dumps(obj=data, ensure_ascii=False, indent=2), data=data, command=call.command)


def execute_unbound(*, call: ToolCall) -> ToolResult:
    """Reject execution without composed runtime dependencies"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires injected task owners")


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe read-only access to runtime task information"""
    return PermissionRequest(risk=RiskAssessment(level="read_only", facts=("Reads background task and subagent activity",)), operation="tasks", parameters=call.args)


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="tasks",
        description="Inspect active background shell jobs, subagent runs and phases with prompts, dependencies, models, timing, cancellation, usage, tool calls, output and results. Does not wait or consume completion notifications",
        input_schema={
            "type": "object",
            "properties": {
                "id": {"type": "string", "minLength": 1, "description": "Shell job or subagent run ID for full details, including completed work"},
                "include_finished": {"type": "boolean", "description": "Include retained completed jobs and runs, default false"},
            },
            "additionalProperties": False,
        },
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM, AgentMode.PLANNING}), scheduling="parallel_safe", stream_phase="inline", read_only=True, background_inspection=True),
        category="context",
    ),
    handler=execute_unbound,
    permission_assessor=assess_permission,
)
