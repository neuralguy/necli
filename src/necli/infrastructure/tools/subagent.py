from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from necli.application.agent.subagent_api import resolve_subagent_task_model
from necli.application.agent.subagents.control import SubagentControl
from necli.application.agent.subagents.format import format_subagent_results
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.application.model_routes import ModelRouteResolver
from necli.application.presets.service import AgentPresetService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.providers.service import ProviderService
from necli.core.models.agent import ModelSelection
from necli.core.models.agent_events import (
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunStarted,
)
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.background import BackgroundManager
from necli.core.ports.cancellation import CancellationSourceFactory
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.subagents import SubagentStoreFactory
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import WorkspaceProvisioner
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


class SubagentTool:
    """Orchestrate subagent tasks and publish their lifecycle events"""

    def __init__(
        self,
        *,
        model: ModelSelection,
        working_directory: Path,
        event_sink: EventSink,
        max_concurrency: int,
        background_tasks: set[asyncio.Task],
        background: bool,
        background_supervisor: BackgroundManager,
        cancellation_factory: CancellationSourceFactory,
        provisioner: WorkspaceProvisioner,
        preset_service: AgentPresetService,
        scheduler: SubagentScheduler,
        store_factory: SubagentStoreFactory,
        model_access: ModelAccess,
        routes: ModelRouteResolver,
        providers: ProviderService,
        prompt_assembler_factory: Callable[..., PromptContextAssembler],
        prompt_builder: PromptBuilder,
        build_system_extension: Callable[..., str],
        catalog: ToolCatalog,
        executor_factory: Callable[..., ToolExecutor],
        foreground_timeout_seconds: float,
        diagnostics: DiagnosticSink,
    ) -> None:
        """Store run-scoped orchestration, prompt, and task dependencies"""
        self.model = model
        self.working_directory = working_directory
        self.event_sink = event_sink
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
        self.max_concurrency = max_concurrency
        self.background_tasks = background_tasks
        self.background = background
        self.background_supervisor = background_supervisor

    async def execute(self, *, call: ToolCall) -> ToolResult:
        """Execute or schedule one subagent request"""
        task_specs, summary = build_subagent_task_specs(args=call.args)
        tasks = [
            SubagentTask(
                prompt=spec["prompt"],
                role=spec["role"],
                model=spec.get("model"),
                provider=spec.get("provider"),
                preset=spec.get("preset"),
                depends_on=list(spec.get("depends_on") or []),
                phase=spec.get("phase"),
                label=spec.get("label"),
                model_route=spec.get("model_route"),
                include_dependency_context=spec.get("include_dependency_context", False),
            )
            for spec in task_specs
        ]

        task_models = []

        for task in tasks:
            preset_model = None

            if task.preset:
                preset = self.preset_service.load(name=task.preset)

                if preset is not None:
                    preset_model = preset.model

            _, task_model = resolve_subagent_task_model(
                requested_model=task.model,
                requested_provider=task.provider,
                preset_model=preset_model,
                role=task.role,
                model_route=task.model_route,
                default_provider_id=self.model.provider_id,
                default_model_id=self.model.model_id,
                routes=self.routes,
                providers=self.providers,
            )
            task_models.append(task_model)

        run_id = gen_run_id()
        controls = [SubagentControl(cancellation_factory=self.cancellation_factory) for _ in tasks]
        raw_args = call.args
        self.event_sink.emit(
            event=SubagentRunStarted(
                run_id=run_id,
                tasks=tuple(tasks),
                model_labels=tuple(task_models),
                controls=tuple(controls),
                name=str(raw_args.get("name") or raw_args.get("goal") or ""),
                phased=isinstance(raw_args.get("phases"), list),
            )
        )
        orchestrator = SubagentOrchestrator(
            model=self.model,
            working_dir=str(self.working_directory),
            event_sink=self.event_sink,
            run_id=run_id,
            controls=controls,
            max_concurrency=self.max_concurrency,
            provisioner=self.provisioner,
            preset_service=self.preset_service,
            scheduler=self.scheduler,
            store_factory=self.store_factory,
            model_access=self.model_access,
            routes=self.routes,
            providers=self.providers,
            prompt_assembler_factory=self.prompt_assembler_factory,
            prompt_builder=self.prompt_builder,
            build_system_extension=self.build_system_extension,
            catalog=self.catalog,
            executor_factory=self.executor_factory,
            foreground_timeout_seconds=self.foreground_timeout_seconds,
            diagnostics=self.diagnostics,
            isolate=raw_args.get("isolate", False),
        )

        async def run_and_emit() -> list[SubagentResult]:
            """Run orchestration and publish its terminal event"""
            try:
                results = await orchestrator.run(tasks=tasks)
            except asyncio.CancelledError:
                for control in controls:
                    control.request_cancel()

                self.event_sink.emit(event=SubagentRunFinished(run_id=run_id, results=()))
                raise
            except Exception as error:
                for index, _task in enumerate(tasks):
                    self.event_sink.emit(
                        event=SubagentProgressEvent(
                            run_id=run_id,
                            index=index,
                            kind="error",
                            text=f"{type(error).__name__}: {error}",
                        )
                    )

                self.event_sink.emit(event=SubagentRunFinished(run_id=run_id, results=()))
                raise

            self.event_sink.emit(event=SubagentRunFinished(run_id=run_id, results=tuple(results)))
            return results

        if not self.background:
            results = await run_and_emit()
            status = "ok"

            if any(result.error for result in results):
                status = "error"

            return ToolResult(
                name="subagent",
                status=status,
                output=f"Subagent run {summary}\n\n{format_subagent_results(results=results, run_dir=orchestrator.run_dir)}",
                exit_code=int(status == "error"),
                command=call.command,
                result_kind="subagent",
            )

        background_started = False

        def publish_cancellation() -> None:
            """Deliver a terminal result for the original tool call on cancellation.

            Merely decrementing the supervisor's running counter strands the
            parent turn in its waiting state without a result to consume.
            """
            self.background_supervisor.publish_external_result(
                result=ToolResult(
                    name="subagent",
                    status="error",
                    exit_code=1,
                    command=call.command,
                    output="[background subagents cancelled]",
                    source_call_id=call.id,
                    result_kind="subagent",
                )
            )

        async def finish_in_background() -> None:
            """Publish one scheduled run's completion result"""
            nonlocal background_started
            background_started = True

            try:
                results = await run_and_emit()
            except asyncio.CancelledError:
                publish_cancellation()
                raise
            except Exception as error:
                self.background_supervisor.publish_external_result(
                    result=ToolResult(
                        name="subagent",
                        status="error",
                        output=f"[background subagents failed] {type(error).__name__}: {error}",
                        exit_code=1,
                        command=call.command,
                        source_call_id=call.id,
                        result_kind="subagent",
                    )
                )
                return

            status = "ok"

            if any(result.error for result in results):
                status = "error"

            self.background_supervisor.publish_external_result(
                result=ToolResult(
                    name="subagent",
                    status=status,
                    output=f"[background subagents finished] Subagent run {summary}\n\n{format_subagent_results(results=results, run_dir=orchestrator.run_dir)}",
                    exit_code=int(status == "error"),
                    command=call.command,
                    source_call_id=call.id,
                    result_kind="subagent",
                )
            )

        self.background_supervisor.register_external_work()

        try:
            job = asyncio.create_task(coro=finish_in_background(), name=f"subagent-run-{run_id}")
        except Exception:
            for control in controls:
                control.request_cancel()

            self.background_supervisor.finish_external_work()
            self.event_sink.emit(event=SubagentRunFinished(run_id=run_id, results=()))
            raise

        def release_background_task(task: asyncio.Task) -> None:
            """Release task ownership and finish work cancelled before execution"""
            self.background_tasks.discard(task)

            if not background_started:
                for control in controls:
                    control.request_cancel()

                publish_cancellation()
                self.event_sink.emit(event=SubagentRunFinished(run_id=run_id, results=()))

        self.background_tasks.add(job)
        job.add_done_callback(release_background_task)

        # Per-task controls are bound to their own worker tasks by run_api_subagents.
        # Binding every control to the parent run would cancel *all* subagents
        # when the user stops only one queued task in a later phase.
        return ToolResult(
            name="subagent",
            status="ok",
            exit_code=0,
            command=call.command,
            result_kind="subagent",
            output=(
                f"Started subagent run {summary} in background. "
                "The delegated scope is now off-limits for your own tool calls until "
                "its results are delivered: do NOT investigate, read, or implement "
                "the same work yourself. End your turn with no further calls and the "
                "run resumes automatically on delivery, or wait with poll. Only "
                "non-overlapping work (report skeleton, unrelated tasks) is allowed"
            ),
        )


def gen_run_id() -> str:
    """Create a unique identifier for an isolated run"""
    timestamp = time.strftime("%Y%m%d-%H%M%S")

    return f"{timestamp}-{uuid.uuid4().hex[:6]}"


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the requested delegation"""
    return PermissionRequest(
        risk=RiskAssessment(level="tool", facts=("Delegates work to subagents",)),
        operation="subagent",
        parameters=call.args,
    )


def _subagent_task_schema() -> dict:
    """Describe one executable task and its routing and dependency constraints"""
    return {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "minLength": 1},
            "model": {"type": "string", "minLength": 1},
            "provider": {"type": "string", "minLength": 1},
            "preset": {"type": "string", "minLength": 1},
            "role": {
                "type": "string",
                "enum": ["scout", "implementer", "verifier"],
                "description": "Controls subagent behavior and automatic model routing",
            },
            "model_route": {
                "type": "string",
                "enum": ["auto", "helper", "main"],
                "description": "Selects main/helper without naming a concrete model",
            },
            "label": {"type": "string", "minLength": 1},
            "phase": {"type": "string", "minLength": 1},
            "include_dependency_context": {
                "type": "boolean",
                "default": False,
                "description": "Inject completed dependency results into this task prompt instead of only waiting for them",
            },
            "depends_on": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1},
                "uniqueItems": True,
            },
        },
        "required": ["prompt", "role"],
        "allOf": [{"if": {"required": ["model"]}, "then": {"required": ["provider"]}}],
        "additionalProperties": False,
    }


def _subagent_phase_schema() -> dict:
    """Describe one dependency-ordered phase of executable tasks"""
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "title": {"type": "string", "minLength": 1},
            "depends_on": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1},
                "uniqueItems": True,
            },
            "tasks": {
                "type": "array",
                "items": _subagent_task_schema(),
                "minItems": 1,
                "maxItems": 100,
            },
        },
        "required": ["tasks"],
        "additionalProperties": False,
    }


async def execute_unbound_subagent(*, call: ToolCall) -> ToolResult:
    """Report the absence of run-scoped orchestration dependencies"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires injected subagent collaborators")


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="subagent",
        description=(
            "Delegate work to subagents with separate context. "
            "One subagent (`prompt`): sizable recon (not 1-2 files) or a "
            "plan-ready simple task for a cheaper model. "
            "Big splittable work (`phases`): independent slices in each phase's `tasks[]`, "
            "ordered with `depends_on`. Send all known stages in one call. "
            "A scout-only call is allowed when findings determine decomposition. "
            "Give every task a `phase` (stage name) and a `label` (1-2 words). "
            "Load the `subagents` skill before delegating"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Run label shown in the final result"},
                "goal": {"type": "string", "description": "Alias for name / high-level goal"},
                "isolate": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Environment isolation for ALL subagents in this run. Default false: "
                        "subagents write DIRECTLY into the shared working directory — so you MUST "
                        "split the work into INDEPENDENT slices (each subagent owns distinct "
                        "files; no two touch the same path). Set true to give each subagent an "
                        "isolated git worktree on its own branch (you merge results manually) — "
                        "use this when tasks would otherwise conflict on the same files"
                    ),
                },
                "prompt": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Single-subagent task prompt",
                },
                "model": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Model override (display_name or model_id)",
                },
                "provider": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Provider override for the model",
                },
                "preset": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Preset name from .data/agents/ (manage via /agents)",
                },
                "role": _subagent_task_schema()["properties"]["role"],
                "model_route": _subagent_task_schema()["properties"]["model_route"],
                "label": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Short task name shown in the subagent panel",
                },
                "phase": {"type": "string", "minLength": 1, "description": "Display phase name"},
                "include_dependency_context": {
                    "type": "boolean",
                    "default": False,
                    "description": "Inject completed dependency results into this task prompt instead of only waiting for them",
                },
                "depends_on": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "uniqueItems": True,
                    "description": "1-based task indices that must finish before this task",
                },
                "phases": {
                    "type": "array",
                    "items": _subagent_phase_schema(),
                    "minItems": 1,
                    "description": "Dependency-ordered phases run sequentially in one call. Each phase contains parallel tasks",
                },
            },
            "oneOf": [
                {"required": ["prompt", "role"], "not": {"required": ["phases"]}},
                {"required": ["phases"], "not": {"required": ["prompt"]}},
            ],
            "allOf": [{"if": {"required": ["model"]}, "then": {"required": ["provider"]}}],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}),
            scheduling="serial",
            stream_phase="after_stream",
            background_capable=True,
        ),
        category="agent",
        result_kind="subagent",
    ),
    handler=execute_unbound_subagent,
    permission_assessor=assess_permission,
    permission_required=False,
    strict_schema=False,
)
