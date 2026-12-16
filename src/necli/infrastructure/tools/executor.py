import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from inspect import isawaitable, iscoroutinefunction
from pathlib import Path
from time import monotonic

from necli.application.sandbox import SandboxSettings
from necli.application.workspace_context import (
    SandboxDenied,
    sandbox_roots,
    use_sandbox,
    use_working_dir,
)
from necli.core.models.agent_events import (
    ActivityChanged,
    RoundProgressEvent,
    ToolFinished,
    ToolStarted,
)
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.cancellation import CancellationSource, CancellationSourceFactory
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.hooks import HookPort
from necli.core.ports.permission import PermissionPolicy
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry


class RegistryToolExecutor:
    """Execute concrete tools using run-owned state and lifecycle policy"""

    def __init__(self, *, registry: ToolRegistry, catalog: RegistryToolCatalog, permission_policy: PermissionPolicy, event_sink: EventSink, hooks: HookPort, diagnostics: DiagnosticSink, cancellation_factory: CancellationSourceFactory, mode: AgentMode, handler_context: Callable[..., AbstractContextManager], bind_cancellation: Callable[..., None], prepare_result: Callable[..., None] | None = None, sandbox_workspace: Path | None = None) -> None:
        """Store dependencies and explicit handler-context and cancellation callbacks"""
        self.registry = registry
        self.catalog = catalog
        self.permission_policy = permission_policy
        self.event_sink = event_sink
        self.hooks = hooks
        self.diagnostics = diagnostics
        self.cancellation_factory = cancellation_factory
        self.mode = mode
        self.handler_context = handler_context
        self.bind_cancellation = bind_cancellation
        self.prepare_result = prepare_result
        self.sandbox_workspace = sandbox_workspace

    async def _dispatch(self, *, tool: RegisteredTool, call: ToolCall, working_directory: Path, cancellation: CancellationSource, prepared: dict) -> ToolResult:
        """Run a handler inside its explicitly supplied execution context"""
        def invoke() -> ToolResult:
            """Invoke the synchronous handler in its worker context"""
            with self.handler_context(working_directory=working_directory, cancellation=cancellation):
                return tool.handler(call=call, **prepared)

        if iscoroutinefunction(tool.handler):
            with self.handler_context(working_directory=working_directory, cancellation=cancellation):
                return await tool.handler(call=call, **prepared)

        result = await asyncio.to_thread(invoke)

        if isawaitable(result):
            with self.handler_context(working_directory=working_directory, cancellation=cancellation):
                return await result

        return result

    async def execute(self, *, call: ToolCall, working_directory: Path) -> ToolResult:
        """Apply the saved filesystem policy to the entire tool invocation"""
        try:
            workspace = self.sandbox_workspace

            if workspace is None:
                workspace = working_directory

            roots = SandboxSettings.load(settings=self.catalog.settings).roots(workspace=workspace)
        except (OSError, ValueError, RuntimeError) as error:
            return self._sandbox_error(call=call, error=f"[sandbox] {error}")

        with use_sandbox(roots=roots):
            try:
                return await self._execute(call=call, working_directory=working_directory)
            except SandboxDenied as error:
                return self._sandbox_error(call=call, error=str(error))

    def _sandbox_error(self, *, call: ToolCall, error: str) -> ToolResult:
        """Return a policy denial using the regular tool result channel"""
        result = ToolResult(name=call.tool_name, status="error", output=error, exit_code=1, command=call.command, source_call_id=call.id)

        if self.prepare_result is not None:
            self.prepare_result(result=result)

        tool = self.registry.get(name=call.tool_name)

        if tool is not None and tool.descriptor.category != "control":
            self.event_sink.emit(event=ToolFinished(call=call, result=result, elapsed_seconds=0.0))

        return result

    async def _execute(self, *, call: ToolCall, working_directory: Path) -> ToolResult:
        """Execute a canonical call after effective-schema validation and lifecycle checks"""
        tool = self.registry.get(name=call.tool_name)

        if tool is None or not self.catalog.is_visible(tool=tool, mode=self.mode):
            names = self.catalog.available_names(mode=self.mode)
            error = f"Unknown tool '{call.tool_name}'. Available tools: {', '.join(names)}"
            return ToolResult(name=call.tool_name, status="error", output=error, exit_code=1, command=call.command, source_call_id=call.id)

        if not self.catalog.is_enabled(name=call.tool_name):
            error = f"Tool '{call.tool_name}' is disabled"
            return ToolResult(name=call.tool_name, status="error", output=error, exit_code=1, command=call.command, source_call_id=call.id)

        restricted = sandbox_roots() is not None

        if restricted and tool.requires_unrestricted_filesystem:
            return self._sandbox_error(call=call, error=f"[sandbox] Tool '{call.tool_name}' requires access to all folders")

        descriptor = self.catalog.available_descriptor(tool=tool, mode=self.mode)

        if descriptor is None:
            names = self.catalog.available_names(mode=self.mode, exclude=call.tool_name)
            error = f"Tool '{call.tool_name}' is not available in {self.mode.value} mode. Available tools: {', '.join(names)}"
            return ToolResult(name=call.tool_name, status="error", output=error, exit_code=1, command=call.command, source_call_id=call.id)

        normalized, error = validate_and_normalize(tool_name=call.tool_name, args=call.args, descriptor=descriptor)

        if error:
            result = ToolResult(name=call.tool_name, status="error", output=error, exit_code=1, command=call.command, source_call_id=call.id)

            if self.prepare_result is not None:
                self.prepare_result(result=result)

            if descriptor.category != "control":
                self.event_sink.emit(event=ToolFinished(call=call, result=result, elapsed_seconds=0.0))

            return result

        call.args = normalized

        prepared = {}
        if tool.prepare is not None:
            try:
                prepared["prepared"] = tool.prepare(call=call, working_directory=working_directory)
            except (OSError, ValueError, RuntimeError) as error:
                result = ToolResult(name=call.tool_name, status="error", output=str(error), exit_code=1, command=call.command, source_call_id=call.id)
                if self.prepare_result is not None:
                    self.prepare_result(result=result)
                self.event_sink.emit(event=ToolFinished(call=call, result=result, elapsed_seconds=0.0))
                return result

        if tool.permission_required:
            with use_working_dir(path=str(working_directory)):
                request = tool.permission_assessor(call=call)

            decision = await self.permission_policy.decide(request=request)

            if not decision.allowed:
                reason = decision.reason or "Tool execution denied"
                result = ToolResult(name=call.tool_name, status="error", output=f"[permission denied] {reason}", exit_code=1, command=call.command, source_call_id=call.id)

                if self.prepare_result is not None:
                    self.prepare_result(result=result)

                self.event_sink.emit(event=ToolStarted(call=call))
                self.event_sink.emit(event=ToolFinished(call=call, result=result, elapsed_seconds=0.0))
                self.diagnostics.transcript(role="tool", payload=result.output, values={"tool": call.tool_name, "call_id": call.id, "permission_denied": True})
                return result

        if not restricted:
            outcome = self.hooks.run(event="PreToolUse", payload={"tool_name": call.tool_name, "tool_input": dict(call.args)}, working_directory=working_directory)

            if outcome.get("blocked"):
                return ToolResult(name=call.tool_name, status="error", output=outcome.get("block_reason") or "Blocked by PreToolUse hook", exit_code=2, command=call.command, source_call_id=call.id)

        cancellation = self.cancellation_factory()
        values = {"tool": call.tool_name, "category": descriptor.category, "call_id": call.id}
        started = monotonic()
        self.bind_cancellation(cancellation=cancellation)

        if descriptor.category != "control":
            self.event_sink.emit(event=ToolStarted(call=call))
            self.event_sink.emit(event=RoundProgressEvent(kind="call_started", call=call.tool_name))
            self.event_sink.emit(event=ActivityChanged(activity="tool"))

        self.diagnostics.record(level="debug", event_name="tool.execution.started", message="Tool execution started", values=values)

        try:
            try:
                result = await self._dispatch(tool=tool, call=call, working_directory=working_directory, cancellation=cancellation, prepared=prepared)
            except SandboxDenied as error:
                result = ToolResult(name=call.tool_name, status="error", output=str(error), exit_code=1, command=call.command)
            except Exception as exception:
                self.diagnostics.record(level="warning", event_name="tool.error", message=f"Tool {call.tool_name} raised {type(exception).__name__}: {exception}", values=values)
                result = ToolResult(name=call.tool_name, status="error", output=f"Internal tool error: {type(exception).__name__}: {exception}", exit_code=1, command=call.command)

            if not result.elapsed:
                result.elapsed = monotonic() - started

            result.source_call_id = call.id
            if not restricted:
                outcome = self.hooks.run(event="PostToolUse", payload={"tool_name": call.tool_name, "tool_input": dict(call.args), "tool_response": {"status": result.status, "exit_code": result.exit_code}}, working_directory=working_directory)
                context = outcome.get("context_text", "")

                if context:
                    separator = ""

                    if result.output:
                        separator = "\n\n"

                    result.output = f"{result.output}{separator}[hook] {context}"

            self.diagnostics.record(level="debug", event_name="tool.execution.finished", message="Tool execution finished", values={**values, "status": result.status, "exit_code": result.exit_code, "elapsed_seconds": result.elapsed})
            self.diagnostics.transcript(role="tool", payload=result.output, values={**values, "args": dict(call.args)})

            if self.prepare_result is not None:
                self.prepare_result(result=result)

            if descriptor.category != "control":
                self.event_sink.emit(event=ToolFinished(call=call, result=result, elapsed_seconds=result.elapsed))
                self.event_sink.emit(event=RoundProgressEvent(kind="call_finished", call=call.tool_name, outcome=result.status))

            return result
        except asyncio.CancelledError:
            cancellation.cancel()
            raise
        finally:
            self.bind_cancellation(cancellation=None)

            if descriptor.category != "control":
                self.event_sink.emit(event=ActivityChanged(activity="idle"))
