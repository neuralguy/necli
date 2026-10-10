from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from necli.application.agent.subagent_api import run_api_subagents
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.model_routes import ModelRouteResolver
from necli.application.presets.service import AgentPresetService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.providers.service import ProviderService
from necli.core.models.agent import ModelSelection
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.workspace import WorkspaceLease, WorkspaceSetupError
from necli.core.ports.cancellation import SubagentControlPort
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.subagents import SubagentStoreFactory
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import WorkspaceProvisioner


class SubagentOrchestrator:
    """Coordinate auxiliary model loops with optional isolated workspaces"""

    def __init__(
        self,
        *,
        model: ModelSelection,
        working_dir: str,
        event_sink: EventSink,
        run_id: str,
        controls: list[SubagentControlPort],
        max_concurrency: int,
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
        isolate: bool = False,
    ) -> None:
        """Store required prompt, execution, and run state collaborators"""
        self._model = model
        self._working_dir = working_dir
        self._event_sink = event_sink
        self._run_id = run_id
        self._controls = controls
        self._max_concurrency = max_concurrency
        self._provisioner = provisioner
        self._preset_service = preset_service
        self._scheduler = scheduler
        self._store_factory = store_factory
        self._diagnostics = diagnostics
        self._model_access = model_access
        self._routes = routes
        self._providers = providers
        self._prompt_assembler_factory = prompt_assembler_factory
        self._prompt_builder = prompt_builder
        self._build_system_extension = build_system_extension
        self._catalog = catalog
        self._executor_factory = executor_factory
        self._foreground_timeout_seconds = foreground_timeout_seconds
        self._isolate = isolate
        self.run_dir: str | None = None

    async def run(self, tasks: list[SubagentTask]) -> list[SubagentResult]:
        """Prepare scratch persistence and workspaces before executing task waves"""
        tasks = tasks[:100]

        if not tasks:
            return []

        store = self._store_factory(run_id=self._run_id)
        store.initialize(total=len(tasks))
        self.run_dir = str(store.run_directory)
        leases: list[WorkspaceLease | None] = [None] * len(tasks)

        if self._isolate:
            try:
                leases = list(
                    self._provisioner.prepare(
                        working_directory=Path(self._working_dir),
                        run_id=self._run_id,
                        count=len(tasks),
                    )
                )
            except WorkspaceSetupError as error:
                results = []

                for index, task in enumerate(tasks):
                    result = SubagentResult(
                        task_index=index,
                        response="",
                        error=str(error),
                        phase=task.phase or "",
                        label=task.label or "",
                    )
                    self._event_sink.emit(
                        event=SubagentProgressEvent(
                            run_id=self._run_id, index=index, kind="error", text=result.error
                        )
                    )
                    await store.append(result=result, total=len(tasks))
                    results.append(result)

                return results

        proof = (
            f"Working directory: {Path(self._working_dir).absolute()}\n"
            f"Today's date: {datetime.now().strftime('%a %b %d %H:%M:%S %Y')}"
        )
        return await run_api_subagents(
            tasks=tasks,
            proof=proof,
            default_provider_id=self._model.provider_id,
            default_model_id=self._model.model_id,
            event_sink=self._event_sink,
            run_id=self._run_id,
            controls=self._controls,
            max_concurrency=self._max_concurrency,
            leases=leases,
            project_root=self._working_dir,
            provisioner=self._provisioner,
            preset_service=self._preset_service,
            scheduler=self._scheduler,
            store=store,
            model_access=self._model_access,
            routes=self._routes,
            providers=self._providers,
            prompt_assembler_factory=self._prompt_assembler_factory,
            prompt_builder=self._prompt_builder,
            build_system_extension=self._build_system_extension,
            catalog=self._catalog,
            executor_factory=self._executor_factory,
            foreground_timeout_seconds=self._foreground_timeout_seconds,
            diagnostics=self._diagnostics,
        )
