from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import Any

from necli.core.models.permission import PermissionRequest
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolResult
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.hooks import HookPort
from necli.core.ports.permission import PermissionPolicy
from necli.core.ports.tools import ToolExecutor


class ToolExecutionService:
    """Coordinate permission, hooks, dispatch, timing, and diagnostics without owning dispatch"""

    def __init__(
        self,
        *,
        executor: ToolExecutor,
        hooks: HookPort,
        permission_policy: PermissionPolicy,
        diagnostics: DiagnosticSink,
    ) -> None:
        """Store the execution, hook, permission, and diagnostic collaborators"""
        self.executor = executor
        self.hooks = hooks
        self.permission_policy = permission_policy
        self.diagnostics = diagnostics

    async def execute(
        self,
        *,
        call: ToolCall,
        descriptor: ToolDescriptor,
        permission_request: PermissionRequest,
        working_directory: Path,
    ) -> ToolResult:
        """Evaluate permission, run hooks, dispatch the executor, and record diagnostics"""
        decision = await self.permission_policy.decide(request=permission_request)

        if not decision.allowed:
            return ToolResult(
                name=call.tool_name,
                status="error",
                output=decision.reason or "Tool execution denied",
                exit_code=1,
                command=call.command,
                source_call_id=call.id,
            )

        outcome = self.hooks.run(
            event="PreToolUse",
            payload={"tool_name": call.tool_name, "tool_input": dict(call.args)},
            working_directory=working_directory,
        )

        if outcome.get("blocked"):
            return ToolResult(
                name=call.tool_name,
                status="error",
                output=outcome.get("block_reason") or "Blocked by PreToolUse hook",
                exit_code=2,
                command=call.command,
                source_call_id=call.id,
            )

        values: dict[str, Any] = {
            "tool": call.tool_name,
            "category": descriptor.category,
            "call_id": call.id,
        }
        started = monotonic()
        self.diagnostics.record(
            level="debug",
            event_name="tool.execution.started",
            message="Tool execution started",
            values=values,
        )

        try:
            result = await self.executor.execute(call=call, working_directory=working_directory)
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="tool.error",
                message=f"Tool {call.tool_name} raised {type(error).__name__}: {error}",
                values=values,
            )
            result = ToolResult(
                name=call.tool_name,
                status="error",
                output=f"Internal tool error: {type(error).__name__}: {error}",
                exit_code=1,
                command=call.command,
            )

        if not result.elapsed:
            result.elapsed = monotonic() - started

        result.source_call_id = call.id
        outcome = self.hooks.run(
            event="PostToolUse",
            payload={
                "tool_name": call.tool_name,
                "tool_input": dict(call.args),
                "tool_response": {"status": result.status, "exit_code": result.exit_code},
            },
            working_directory=working_directory,
        )
        context = outcome.get("context_text", "")

        if context:
            separator = ""

            if result.output:
                separator = "\n\n"

            result.output = f"{result.output}{separator}[hook] {context}"

        self.diagnostics.record(
            level="debug",
            event_name="tool.execution.finished",
            message="Tool execution finished",
            values={
                **values,
                "status": result.status,
                "exit_code": result.exit_code,
                "elapsed_seconds": result.elapsed,
            },
        )
        self.diagnostics.transcript(
            role="tool", payload=result.output, values={**values, "args": dict(call.args)}
        )
        return result
