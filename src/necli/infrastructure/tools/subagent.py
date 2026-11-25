from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from collections.abc import Awaitable, Callable

from necli.core.models.agent_events import AgentNotice, SubagentProgressEvent, SubagentRunArchiveCompleted, SubagentRunFinished, SubagentRunStarted
from necli.core.models.archive import ArchiveReference
from necli.application.agent.subagents.control import SubagentControl
from necli.application.agent.subagents.format import format_subagent_results
from necli.core.models.subagents import SubagentTask
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagent_api import resolve_subagent_task_model
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.model_routes import ModelRouteResolver
from necli.application.presets.service import AgentPresetService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.providers.service import ProviderService
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentResult
from necli.core.models.effects import ResourceEffect
from necli.core.ports.background import BackgroundManager
from necli.core.ports.cancellation import CancellationSourceFactory
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.subagents import SubagentStoreFactory
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import WorkspaceProvisioner
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.events import EventSink
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.application.agent.subagents.specs import build_subagent_task_specs


class SubagentTool:
    """Orchestrate subagent tasks and publish their lifecycle events"""

    def __init__(
        self, *, model: ModelSelection, working_directory: Path, event_sink: EventSink,
        max_concurrency: int, background_tasks: set[asyncio.Task], background: bool,
        background_supervisor: BackgroundManager, cancellation_factory: CancellationSourceFactory,
        provisioner: WorkspaceProvisioner, preset_service: AgentPresetService,
        scheduler: SubagentScheduler, store_factory: SubagentStoreFactory,
        model_access: ModelAccess, routes: ModelRouteResolver, providers: ProviderService,
        prompt_assembler_factory: Callable[..., PromptContextAssembler],
        prompt_builder: PromptBuilder, build_system_extension: Callable[..., tuple[str, ...]],
        catalog: ToolCatalog, executor_factory: Callable[..., ToolExecutor],
        foreground_timeout_seconds: float, diagnostics: DiagnosticSink,
        mode: str = "agent", save_run: Callable[..., Awaitable[tuple[ArchiveReference, ...]]] | None = None,
    ) -> None:
        """Store run-scoped orchestration, prompt, and task dependencies"""
        self.model = model
        self.working_directory = working_directory
        self.event_sink = event_sink
        self.save_run = save_run
        self.cancellation_factory = cancellation_factory
        self.provisioner = provisioner
        self.preset_service = preset_service
        self.scheduler = scheduler
        self.store_factory = store_factory
        self.model_access = model_access
        self.routes = routes
        self.providers = providers
        self.prompt_assembler_factory = prompt_assembler_factory
        self.prompt_builder = prompt_builder
        self.build_system_extension = build_system_extension
        self.catalog = catalog
        self.executor_factory = executor_factory
        self.foreground_timeout_seconds = foreground_timeout_seconds
        self.diagnostics = diagnostics
        self.mode = mode
        self.max_concurrency = max_concurrency
        self.background_tasks = background_tasks
        self.background = background
        self.background_supervisor = background_supervisor
        self._running_foreground = False

    async def execute(self, *, call: ToolCall) -> ToolResult:
        """Execute or schedule one subagent request"""
        if self._running_foreground or any(
            not job.done() and job.get_name().startswith("subagent-run-")
            for job in self.background_tasks
        ):
            return ToolResult(name="subagent", status="error", exit_code=1, command=call.command,
                              output="Agent mode allows only one active subagent")
        try:
            tasks, summary = build_subagent_task_specs(
                args=call.args, mode=self.mode,
                presets={preset.name: preset for preset in self.preset_service.list()},
            )
            self.validate_task(task=tasks[0], index=1)
        except ValueError as error:
            return ToolResult(name="subagent", status="error", exit_code=1, command=call.command,
                              output=f"Invalid subagent request: {error}")

        task_models = []

        for task in tasks:
            preset_model = None
            preset_provider = None

            if task.preset:
                preset = task.preset_snapshot

                if preset is not None:
                    preset_model = preset.model
                    preset_provider = preset.provider

            _, task_model = resolve_subagent_task_model(
                requested_model=task.model, requested_provider=task.provider, preset_model=preset_model,
                preset_provider=preset_provider, role=task.role, model_route=task.model_route, default_provider_id=self.model.provider_id,
                default_model_id=self.model.model_id, routes=self.routes, providers=self.providers,
            )
            task_models.append(task_model)

        run_id = gen_run_id()
        controls = [
            SubagentControl(
                cancellation_factory=self.cancellation_factory,
                on_cancel=lambda index=index, task=task: self.background_supervisor.record_interruption(
                    message=f"[Subagent interrupted by user: {run_id}, worker {index}]\nTask: {task.label or task.prompt}",
                ),
            )
            for index, task in enumerate(tasks, start=1)
        ]
        started = SubagentRunStarted(run_id=run_id, tasks=tuple(tasks), model_labels=tuple(task_models), controls=tuple(controls))
        orchestrator = self.orchestrator(run_id=run_id, controls=controls)

        async def finish_run(*, results: tuple[SubagentResult, ...]) -> None:
            """Project completion then await durable publication before delivery"""
            self.event_sink.emit(event=SubagentRunFinished(run_id=run_id, results=results))
            await self.archive(run_id=run_id)

        async def run_and_emit() -> list[SubagentResult]:
            """Run orchestration and publish its terminal event"""
            self.event_sink.emit(event=started)

            try:
                results = await orchestrator.run(tasks=tasks)
            except asyncio.CancelledError:
                for control in controls:
                    control.request_cancel()

                await finish_run(results=())
                raise
            except Exception as error:
                for index, _task in enumerate(tasks):
                    self.event_sink.emit(event=SubagentProgressEvent(
                        run_id=run_id, index=index, kind="error", text=f"{type(error).__name__}: {error}",
                    ))

                await finish_run(results=())
                raise

            await finish_run(results=tuple(results))
            return results

        return await self._deliver(call=call, tasks=tasks, controls=controls, run_id=run_id, summary=summary, run_and_emit=run_and_emit)

    def validate_task(self, *, task: SubagentTask, index: int) -> None:
        """Check explicit model selections and resolved role presets"""
        if task.model and task.model != "default":
            provider = self.providers.get_provider(provider_id=task.provider)

            if provider is None or not provider.enabled:
                raise ValueError(f"task {index}: unavailable provider {task.provider!r}")

            if not any(model.model_id == task.model for model in provider.models):
                raise ValueError(f"task {index}: unknown model {task.model!r} for provider {task.provider!r}")

        if task.preset:
            selected = task.preset_snapshot
            if selected is None or selected.base != task.role:
                raise ValueError(f"task {index}: invalid preset snapshot {task.preset!r}")
            if selected.model and selected.model != "main" and (not task.model or task.model == "default"):
                if selected.provider:
                    provider = self.providers.get_provider(provider_id=selected.provider)
                    if provider is None or not provider.enabled or not any(model.model_id == selected.model for model in provider.models):
                        raise ValueError(f"task {index}: unknown preset model {selected.model!r} for provider {selected.provider!r}")
                elif self.providers.resolve_model(query=selected.model) is None:
                    raise ValueError(f"task {index}: unknown preset model {selected.model!r}")

    def orchestrator(self, *, run_id: str, controls: list[SubagentControl]) -> SubagentOrchestrator:
        """Create the common worker orchestrator with isolated auxiliary controls"""
        return SubagentOrchestrator(
            model=self.model, working_dir=str(self.working_directory), event_sink=self.event_sink,
            run_id=run_id, controls=controls, max_concurrency=self.max_concurrency,
            provisioner=self.provisioner, preset_service=self.preset_service, scheduler=self.scheduler,
            store_factory=self.store_factory, model_access=self.model_access, routes=self.routes,
            providers=self.providers, prompt_assembler_factory=self.prompt_assembler_factory,
            prompt_builder=self.prompt_builder, build_system_extension=self.build_system_extension,
            catalog=self.catalog, executor_factory=self.executor_factory,
            foreground_timeout_seconds=self.foreground_timeout_seconds, diagnostics=self.diagnostics,
            aux_control_factory=lambda: SubagentControl(cancellation_factory=self.cancellation_factory),
        )

    async def archive(self, *, run_id: str) -> None:
        """Await live progress archival before releasing run inspection state"""
        if self.save_run is None:
            return

        async def publish() -> None:
            """Report archival success or failure to live presenters"""
            try:
                telegram = await self.save_run(run_id=run_id)
            except Exception as error:
                self.event_sink.emit(event=SubagentRunArchiveCompleted(run_id=run_id, saved=False))
                self.event_sink.emit(event=AgentNotice(code="subagent.archive_failed", parameters={"error": str(error)}, level="error"))
                raise

            self.event_sink.emit(event=SubagentRunArchiveCompleted(run_id=run_id, saved=True, telegram=telegram))

        checkpoint = asyncio.create_task(coro=publish())

        try:
            await asyncio.shield(arg=checkpoint)
        except asyncio.CancelledError:
            await asyncio.shield(arg=checkpoint)
            raise

    async def _deliver(self, *, call, tasks, controls, run_id, summary, run_and_emit) -> ToolResult:
        """Keep standalone foreground and background delivery semantics"""

        if not self.background:
            self._running_foreground = True
            try:
                results = await run_and_emit()
            finally:
                self._running_foreground = False
            status = "ok"

            if any(result.error for result in results):
                status = "error"

            done_count = sum(result.status == "ok" and not result.error for result in results)
            return ToolResult(name="subagent", status=status, output=f"Subagent run {run_id} finished: {done_count} done, {len(results) - done_count} failed\n\n{format_subagent_results(results=results, tasks=tasks)}", exit_code=int(status == "error"), command=call.command, result_kind="subagent", effects=[ResourceEffect(kind="modify", resource=path, metadata={"resource_type": "filesystem"}) for result in results if result.worktree_path is None for path in result.files_changed])

        background_started = False

        async def finish_in_background() -> None:
            """Publish one scheduled run's completion result"""
            nonlocal background_started
            background_started = True

            try:
                results = await run_and_emit()
            except asyncio.CancelledError:
                self.background_supervisor.finish_external_work()
                raise
            except Exception as error:
                if any(control.cancel_requested for control in controls):
                    self.background_supervisor.finish_external_work()
                    return

                self.background_supervisor.publish_external_result(result=ToolResult(name="subagent", status="error", output=f"[background subagents failed] {type(error).__name__}: {error}", exit_code=1, command=call.command, source_call_id=call.id, result_kind="subagent"))
                return

            if any(control.cancel_requested for control in controls):
                self.background_supervisor.finish_external_work()
                return

            status = "ok"

            if any(result.error for result in results):
                status = "error"

            done_count = sum(result.status == "ok" and not result.error for result in results)
            self.background_supervisor.publish_external_result(result=ToolResult(name="subagent", status=status, output=f"Subagent run {run_id} finished: {done_count} done, {len(results) - done_count} failed\n\n{format_subagent_results(results=results, tasks=tasks)}", exit_code=int(status == "error"), command=call.command, source_call_id=call.id, result_kind="subagent", effects=[ResourceEffect(kind="modify", resource=path, metadata={"resource_type": "filesystem"}) for result in results if result.worktree_path is None for path in result.files_changed]))

        self.background_supervisor.register_external_work()
        job = asyncio.create_task(coro=finish_in_background(), name=f"subagent-run-{run_id}")

        def release_background_task(task: asyncio.Task) -> None:
            """Release task ownership and finish work cancelled before execution"""
            self.background_tasks.discard(task)

            if not background_started:
                for control in controls:
                    control.request_cancel()

                self.background_supervisor.finish_external_work()

        self.background_tasks.add(job)
        job.add_done_callback(release_background_task)

        # Per-task controls are bound to their own worker tasks by run_api_subagents.
        # Binding every control to the parent run would cancel *all* subagents
        # when the user stops only one queued task in a later phase.
        return ToolResult(
            name="subagent", status="ok", exit_code=0, command=call.command, result_kind="subagent",
            data={"wait_for_background": True, "subagent_run_id": run_id},
            output=f"Started subagent run {run_id} ({summary}) in background",
        )


def gen_run_id() -> str:
    """Create a unique identifier for an isolated run"""
    timestamp = time.strftime("%Y%m%d-%H%M%S")

    return f"{timestamp}-{uuid.uuid4().hex[:6]}"


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the requested delegation"""
    return PermissionRequest(risk=RiskAssessment(level="tool", facts=("Delegates work to subagents",)), operation="subagent", parameters=call.args)


def _subagent_task_schema() -> dict:
    """Expose the shared public worker task contract"""
    properties = {
        "label": {"type": "string", "minLength": 1, "pattern": r"\S",
                  "description": "Required short name for this task, not the whole run"},
        "role": {"type": "string", "minLength": 1, "description": "Built-in scout, implement, verify or a user role based on them from /agents"},
        "effort": {"type": "string", "enum": ["default", "low", "medium", "high", "xhigh", "max"], "default": "default", "description": "Reasoning effort"},
        "prompt": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "code": {"type": "boolean", "default": False, "description": "Scout only. True returns all source ranges and imports needed for implementation. False returns a detailed textual answer"},
        "acceptance": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": r"\S"}},
        "model": {"type": "string", "minLength": 1, "pattern": r"\S", "default": "default", "description": "Use concrete model and provider IDs together only when the user specifies them, otherwise use default"},
        "provider": {"type": "string", "minLength": 1, "default": "default", "description": "Use concrete model and provider IDs together only when the user specifies them, otherwise use default"},
    }
    return {
        "type": "object", "properties": properties,
        "required": ["label", "prompt", "model", "provider"], "additionalProperties": False,
        "oneOf": [
            {"properties": {"model": {"const": "default"}, "provider": {"const": "default"}}},
            {"properties": {"model": {"not": {"const": "default"}},
                            "provider": {"not": {"const": "default"}}}},
        ],
    }


async def execute_unbound_subagent(*, call: ToolCall) -> ToolResult:
    """Report the absence of run-scoped orchestration dependencies"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires injected subagent collaborators")


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="subagent",
        description=(
            "Delegate work to subagents"
        ),
        input_schema=_subagent_task_schema(),
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}),
            scheduling="serial", stream_phase="after_stream", background_capable=True, delegation=True,
        ),
        category="agent", result_kind="subagent",
    ),
    handler=execute_unbound_subagent, permission_assessor=assess_permission,
    permission_required=False, strict_schema=False,
)
