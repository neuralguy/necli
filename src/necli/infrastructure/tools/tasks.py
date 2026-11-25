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
    """Inspect and cancel background processes and session-owned delegation activity"""

    def __init__(self, *, background: BackgroundProcessControl, subagents: SubagentActivity) -> None:
        """Store the existing process owner and delegation projection"""
        self.background = background
        self.subagents = subagents

    async def execute(self, *, call: ToolCall) -> ToolResult:
        """Inspect tasks or request cancellation on the owning asynchronous loop"""
        identifier = call.args.get("id")
        cancellation = None

        if call.args.get("action", "inspect") == "cancel":
            worker_index = call.args.get("worker_index")
            snapshot = self.background.snapshot(job_id=identifier)

            if snapshot is not None and snapshot.visible and worker_index is None:
                requested = self.background.cancel_background(job_id=identifier)
            else:
                requested = self.subagents.request_cancel(run_id=identifier, worker_index=worker_index)

            if requested is None:
                return ToolResult(name="tasks", status="error", output=f"Task or subagent worker '{identifier}' was not found", exit_code=1, command=call.command)

            cancellation = dict(id=identifier, worker_index=worker_index, requested=requested)

        include_finished = call.args.get("include_finished", False)
        jobs = []

        for snapshot in self.background.snapshots():
            if not snapshot.visible or (identifier is not None and snapshot.id != identifier):
                continue

            if identifier is None and not include_finished and snapshot.status != "running":
                continue

            job = asdict(obj=snapshot)
            end = snapshot.finished_at

            if snapshot.status == "running":
                end = time.monotonic()

            job["elapsed_seconds"] = max(0.0, end - snapshot.started_at)
            jobs.append(job)

        runs = []

        for run in self.subagents.snapshots(run_id=identifier, include_finished=include_finished):
            if identifier is not None and run["id"] != identifier:
                continue

            if identifier is None and not include_finished and run["status"] != "running":
                continue

            end = run["finished_at"]

            if end is None:
                end = time.time()

            run["elapsed_seconds"] = max(0.0, end - run["started_at"])
            runs.append(run)

        if identifier is not None and not jobs and not runs:
            return ToolResult(name="tasks", status="error", output=f"Task or subagent run '{identifier}' was not found", exit_code=1, command=call.command)

        data = dict(shell_jobs=jobs, subagent_runs=runs)

        if cancellation is not None:
            data["cancellation"] = cancellation

        return ToolResult(name="tasks", status="ok", output=json.dumps(obj=data, ensure_ascii=False, indent=2), data=data, command=call.command, full_content=True)


def execute_unbound(*, call: ToolCall) -> ToolResult:
    """Reject execution without composed runtime dependencies"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires injected task owners")


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess inspection separately from runtime task cancellation"""
    if call.args.get("action", "inspect") == "cancel":
        return PermissionRequest(risk=RiskAssessment(level="tool", facts=("Cancels owned background work",)), operation="tasks", parameters=call.args)

    return PermissionRequest(risk=RiskAssessment(level="read_only", facts=("Reads background task and subagent activity",)), operation="tasks", parameters=call.args)


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="tasks",
        description="Inspect or cancel background shell jobs and session-owned subagent runs or individual workers. Inspection includes phases, prompts, dependencies, models, timing, cancellation, usage, tool calls, output and results without waiting or consuming notifications",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["inspect", "cancel"], "description": "Operation to perform, default inspect"},
                "worker_index": {"type": "integer", "minimum": 1, "description": "Public worker index within the specified subagent run to cancel, omit to cancel the entire run"},
                "id": {"type": "string", "minLength": 1, "description": "Shell job or subagent run ID for full details, including completed work"},
                "include_finished": {"type": "boolean", "description": "Include retained completed jobs and runs, default false"},
            },
            "additionalProperties": False,
            "allOf": [
                {"if": {"properties": {"action": {"const": "cancel"}}, "required": ["action"]}, "then": {"required": ["id"]}},
                {"if": {"required": ["worker_index"]}, "then": {"properties": {"action": {"const": "cancel"}}, "required": ["action", "id"]}},
            ],
        },
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM, AgentMode.PLANNING}), scheduling="parallel_safe", stream_phase="after_stream", background_inspection=True),
        category="context",
    ),
    handler=execute_unbound,
    permission_assessor=assess_permission,
)
