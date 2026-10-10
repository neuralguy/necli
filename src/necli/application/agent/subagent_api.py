from __future__ import annotations

import asyncio
import copy
import re
import time
from collections.abc import Callable
from pathlib import Path

from necli.application.agent.loop_kernel import (
    LoopPolicy,
    LoopStop,
    ModelToolLoop,
    RunBudget,
    RunProfile,
    ToolCatalogView,
)
from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.subagents.scheduler import SubagentScheduler, subagent_budgets
from necli.application.context_pruner import prune_messages
from necli.application.model_routes import ModelRouteResolver
from necli.application.presets.service import AgentPresetService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.providers.service import ProviderService
from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.provider_messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.models.workspace import WorkspaceLease
from necli.core.ports.cancellation import SubagentControlPort
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.subagents import SubagentStore
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import WorkspaceProvisioner

MODEL_CALL_TIMEOUT_SEC = 240.0


def _is_git_shell_command(command: str) -> bool:
    """Report whether a shell command invokes Git outside quoted literals"""
    # Remove complete single-quoted and double-quoted shell literals
    unquoted = re.sub(pattern="'[^']*'|\"[^\"]*\"", repl="", string=command, flags=re.DOTALL)
    # Match the Git executable as a whole word in the remaining command
    return re.search(pattern=r"\bgit\b", string=unquoted, flags=re.IGNORECASE) is not None


def resolve_subagent_model(
    *,
    requested: str | None,
    requested_provider: str | None,
    default_provider_id: str,
    default_model_id: str,
    routes: ModelRouteResolver,
    providers: ProviderService,
) -> tuple[str, str]:
    """Resolve an explicit query against the selected provider before global lookup"""
    if not requested or not requested.strip():
        route = routes.effective_route(
            kind="helper", main_provider=default_provider_id, main_model=default_model_id
        )
        return route.provider_id, route.model_id

    query = requested.strip()
    query_lower = query.lower()
    provider_id = (requested_provider or default_provider_id).strip()
    home = providers.get_provider(provider_id=provider_id)

    if home is not None and home.enabled:
        for model in home.models:
            if model.model_id.lower() == query_lower or model.display_name.lower() == query_lower:
                return provider_id, model.model_id

        matches = [
            model.model_id
            for model in home.models
            if query_lower in model.model_id.lower() or query_lower in model.display_name.lower()
        ]

        if len(matches) == 1:
            return provider_id, matches[0]

    if requested_provider:
        return provider_id, query

    found = providers.resolve_model(query=query)

    if found is not None:
        return found

    return default_provider_id, query


def resolve_subagent_task_model(
    *,
    requested_model: str | None,
    requested_provider: str | None,
    preset_model: str | None,
    role: str | None,
    model_route: str | None,
    default_provider_id: str,
    default_model_id: str,
    routes: ModelRouteResolver,
    providers: ProviderService,
) -> tuple[str, str]:
    """Resolve explicit task and preset overrides before route and role defaults"""
    requested = requested_model or preset_model

    if requested:
        return resolve_subagent_model(
            requested=requested,
            requested_provider=requested_provider,
            default_provider_id=default_provider_id,
            default_model_id=default_model_id,
            routes=routes,
            providers=providers,
        )

    if model_route == "main" or (model_route in (None, "auto") and role == "verifier"):
        return default_provider_id, default_model_id

    return resolve_subagent_model(
        requested=None,
        requested_provider=None,
        default_provider_id=default_provider_id,
        default_model_id=default_model_id,
        routes=routes,
        providers=providers,
    )


class _ApiSubagentRunner:
    """Execute one auxiliary session using required injected collaborators"""

    def __init__(
        self,
        *,
        index: int,
        prompt: str,
        provider_id: str,
        model_id: str,
        proof: str,
        event_sink: EventSink,
        run_id: str,
        control: SubagentControlPort,
        lease: WorkspaceLease | None,
        role: str,
        project_root: str,
        model_access: ModelAccess,
        prompt_assembler: PromptContextAssembler,
        prompt_builder: PromptBuilder,
        build_system_extension: Callable[..., str],
        catalog: ToolCatalog,
        executor: ToolExecutor,
        store: SubagentStore,
        foreground_timeout_seconds: float,
        diagnostics: DiagnosticSink,
        dep_context: str = "",
        preset=None,
        max_context_tokens: int = 500_000,
        max_wall_sec: float = 3600.0,
        wave_size: int = 1,
    ) -> None:
        """Store required model, prompt, tool, and cancellation collaborators"""
        self.index = index
        self.prompt = prompt
        self.provider_id = provider_id
        self.model_id = model_id
        self.proof = proof
        self.event_sink = event_sink
        self.run_id = run_id
        self.control = control
        self.lease = lease
        self.role = role
        self.project_root = project_root
        self.working_dir = project_root

        if lease is not None:
            self.working_dir = str(lease.path)

        self.diagnostics = diagnostics
        self.model_access = model_access
        self.prompt_assembler = prompt_assembler
        self.prompt_builder = prompt_builder
        self.build_system_extension = build_system_extension
        self.catalog = catalog
        self.executor = executor
        self.store = store
        self.foreground_timeout_seconds = foreground_timeout_seconds
        self.dep_context = dep_context
        self.preset = preset
        self.max_context_tokens = max_context_tokens
        self.max_wall_sec = max_wall_sec
        self.wave_size = wave_size
        self.iterations = 0
        self._last_input_tokens = 0
        self._spent_tokens = 0
        self._active_iteration = 0
        self.activity_start_time = time.monotonic()
        self.messages: list[BaseMessage] = []

    def _build_system_prompt(self) -> str:
        """Build the prompt for the assigned workspace without scratch filesystem access"""
        proof_lines = self.proof.splitlines()

        for index, line in enumerate(proof_lines):
            if line.startswith("Working directory:"):
                proof_lines[index] = f"Working directory: {self.working_dir}"
                break

        context = self.prompt_assembler.assemble_subagent(
            proof="\n".join(proof_lines),
            working_dir=self.working_dir,
            project_dir=self.project_root,
        )
        preset_name = ""
        preset_body = ""
        branch = None

        if self.preset is not None:
            preset_name = self.preset.name
            preset_body = self.preset.body

        if self.lease is not None:
            branch = self.lease.branch

        extension = self.build_system_extension(
            working_dir=self.working_dir,
            branch=branch,
            preset_name=preset_name,
            preset_body=preset_body,
            dependency_context=self.dep_context,
            wave_size=self.wave_size,
            progress_path=str(self.store.progress_path),
            scratchpad_path=str(self.store.shared_path),
            scratchpad_content="",
            role=self.role,
            foreground_timeout_seconds=self.foreground_timeout_seconds,
        )
        return self.prompt_builder.build(context=context) + extension

    def _tools_schema(self) -> list[dict]:
        """Select role-enabled planning schemas without registry registration access"""
        schemas = []

        for descriptor in self.catalog.descriptors(mode=AgentMode.PLANNING):
            if self.role not in descriptor.policy.allowed_roles:
                continue
            # Investigation-only scouts cannot safely execute arbitrary shell
            # commands: a read-only prompt is not a filesystem permission gate.
            if self.role == "scout" and descriptor.category == "process":
                continue

            parameters = copy.deepcopy(x=dict(descriptor.input_schema))

            if descriptor.policy.background_capable:
                parameters.get("properties", {}).pop("background", None)
                required = parameters.get("required", [])

                if "background" in required:
                    required.remove("background")

            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": descriptor.name,
                        "description": descriptor.description,
                        "parameters": parameters,
                    },
                }
            )

        return schemas

    def _pruned_messages(self) -> list[BaseMessage]:
        """Return the conversation with obsolete blocks removed"""
        messages, _stats = prune_messages(messages=self.messages, diagnostics=self.diagnostics)
        return messages

    def _track_usage(self, usage) -> None:
        """Record model usage and emit response usage facts"""
        self.event_sink.emit(
            event=SubagentProgressEvent(
                run_id=self.run_id,
                index=self.index,
                kind="usage",
                iteration=self.iterations - 1,
                usage=usage,
                model_label=self.model_id,
            )
        )

        if isinstance(usage, dict):
            input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or 0
            self._last_input_tokens = int(input_tokens)
            self._spent_tokens += int(
                usage.get("total_tokens") or int(input_tokens) + int(output_tokens)
            )

    async def _call_model(self) -> tuple[str, list[dict]]:
        """Request one streamed response from the injected model access"""

        def on_chunk(text: str) -> None:
            """Emit one streamed text chunk"""
            self.event_sink.emit(
                event=SubagentProgressEvent(
                    run_id=self.run_id,
                    index=self.index,
                    kind="chunk",
                    text=text,
                    iteration=self.iterations - 1,
                    model_label=self.model_id,
                )
            )

        response = await self.model_access.request(
            selection=ModelSelection(provider_id=self.provider_id, model_id=self.model_id),
            messages=self._pruned_messages(),
            tools=self._tools_schema(),
            on_chunk=on_chunk,
            event_sink=self.event_sink,
        )
        self._track_usage(usage=response.usage_metadata)
        return response.content, response.tool_calls

    async def _call_model_with_retry(self) -> tuple[str, list[dict]]:
        """Retry one model request after a timeout"""
        try:
            return await asyncio.wait_for(self._call_model(), timeout=MODEL_CALL_TIMEOUT_SEC)
        except (asyncio.TimeoutError, TimeoutError):
            pass

        return await asyncio.wait_for(self._call_model(), timeout=MODEL_CALL_TIMEOUT_SEC)

    async def _execute_tool_calls(self, *, calls: list[ToolCall]) -> list[ToolResult]:
        """Execute permitted calls through the injected workspace-bound executor"""
        results = []
        available = {
            descriptor.name: descriptor
            for descriptor in self.catalog.descriptors(mode=AgentMode.PLANNING)
        }

        for call in calls:
            if self.control.cancel_requested:
                break

            descriptor = available.get(call.tool_name)

            if descriptor is None or self.role not in descriptor.policy.allowed_roles:
                results.append(
                    ToolResult(
                        name=call.tool_name,
                        status="error",
                        output=f"Tool '{call.tool_name}' is not available for subagents",
                        exit_code=1,
                        command=call.command,
                    )
                )
                continue

            if descriptor.category == "process" and _is_git_shell_command(
                command=call.args.get("command", "")
            ):
                results.append(
                    ToolResult(
                        name=call.tool_name,
                        status="error",
                        output="Git commands are not available for subagents",
                        exit_code=1,
                        command=call.command,
                    )
                )
                continue

            if descriptor.policy.background_capable:
                call.args["background"] = False

            self.event_sink.emit(
                event=SubagentProgressEvent(
                    run_id=self.run_id,
                    index=self.index,
                    kind="tool_started",
                    call=call,
                    iteration=self.iterations - 1,
                    model_label=self.model_id,
                )
            )
            start = time.monotonic()

            try:
                result = await self.executor.execute(
                    call=call, working_directory=Path(self.working_dir)
                )
            except Exception as error:
                result = ToolResult(
                    name=call.tool_name,
                    status="error",
                    output=f"Tool crashed: {type(error).__name__}: {error}",
                    exit_code=1,
                    command=call.command,
                )

            results.append(result)
            self.event_sink.emit(
                event=SubagentProgressEvent(
                    run_id=self.run_id,
                    index=self.index,
                    kind="tool_finished",
                    call=call,
                    result=result,
                    elapsed=time.monotonic() - start,
                    iteration=self.iterations - 1,
                    model_label=self.model_id,
                )
            )

        return results

    @staticmethod
    def _truncate_tool_output(text: str, limit: int = 30000) -> str:
        """Truncate oversized output while retaining both ends"""
        if len(text) <= limit:
            return text

        half = limit // 2
        return text[:half] + f"\n... [{len(text)} chars, truncated] ...\n" + text[-half:]

    def _append_tool_results_native(
        self, *, tool_calls: list[dict], results: list[ToolResult]
    ) -> None:
        """Append tool output separately from presentation status"""
        buckets: dict[str, list[ToolResult]] = {}

        for result in results:
            buckets.setdefault(result.name, []).append(result)

        for call in tool_calls:
            name = call.get("name") or "shell"
            bucket = buckets.get(name, [])

            if bucket:
                result = bucket.pop(0)
                content = self._truncate_tool_output(text=result.output)

                if result.status == "error":
                    content = f"[error exit={result.exit_code}]\n{content}"
            else:
                content = f"No result for tool {name}"

            self.messages.append(
                ToolMessage(content=content, tool_call_id=call.get("id") or "", name=name)
            )

    async def run(self) -> tuple[str, int, str | None]:
        """Initialize the prompt and execute the common model loop"""
        self.messages.append(SystemMessage(content=self._build_system_prompt()))
        self.messages.append(HumanMessage(content=self.prompt))
        return await self._run_kernel()

    async def _run_kernel(self) -> tuple[str, int, str | None]:
        """Adapt the auxiliary session to the common model and tool loop"""
        runner = self

        class Adapter:
            """Adapt auxiliary model, execution, and conversation operations"""

            async def request(self, *, schemas: list[dict], iteration: int):
                """Request one response and preserve repeated timeout facts"""
                runner.iterations = iteration
                runner._active_iteration = iteration

                try:
                    text, native_calls = await runner._call_model_with_retry()
                except (asyncio.TimeoutError, TimeoutError):
                    return LoopStop(reason="timeout")

                return AIMessage(content=sanitize_response(text=text), tool_calls=native_calls)

            async def execute(self, *, calls: list[ToolCall]) -> list[ToolResult]:
                """Execute tools while preserving deferred cancellation cleanup"""
                runner.control.set_in_tool_thread(in_tool_thread=True)

                try:
                    results = await runner._execute_tool_calls(calls=calls)
                finally:
                    runner.control.set_in_tool_thread(in_tool_thread=False)

                if runner.control.cancel_requested:
                    raise asyncio.CancelledError

                return results

            def append_assistant(self, *, response: AIMessage) -> None:
                """Append one assistant response"""
                runner.messages.append(response)

            def append_tool_results(
                self, *, native_calls: list[dict], results: list[ToolResult], calls: list[ToolCall]
            ) -> None:
                """Append native results in call order"""
                runner._append_tool_results_native(tool_calls=native_calls, results=results)

        class Policy(LoopPolicy):
            """Enforce wall-clock and context limits"""

            def before_request(self, *, iteration: int):
                """Stop at budgets before emitting an iteration fact"""
                if time.monotonic() - runner.activity_start_time > runner.max_wall_sec:
                    return LoopStop(reason="wall")

                if runner._last_input_tokens > runner.max_context_tokens:
                    return LoopStop(reason="context")

                runner.iterations = iteration
                runner.event_sink.emit(
                    event=SubagentProgressEvent(
                        run_id=runner.run_id,
                        index=runner.index,
                        kind="iteration",
                        iteration=iteration - 1,
                        model_label=runner.model_id,
                    )
                )
                return None

            def should_continue(self, *, response: AIMessage, calls: list[ToolCall]) -> bool:
                """Continue only when executable calls remain"""
                return bool(calls)

            def after_tools(
                self, *, response: AIMessage, calls: list[ToolCall], results: list[ToolResult]
            ):
                """Continue after appending executed results"""
                return None

        adapter = Adapter()

        try:
            outcome = await ModelToolLoop().run(
                profile=RunProfile(
                    name="subagent",
                    model=adapter,
                    executor=adapter,
                    policy=Policy(),
                    conversation=adapter,
                ),
                catalog=ToolCatalogView(get_schemas=self._tools_schema),
                budget=RunBudget(max_iterations=None),
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            self.event_sink.emit(
                event=SubagentProgressEvent(
                    run_id=self.run_id,
                    index=self.index,
                    kind="error",
                    text=message,
                    iteration=max(0, self._active_iteration - 1),
                    elapsed=time.monotonic() - self.activity_start_time,
                    model_label=self.model_id,
                )
            )
            return "", self.iterations, message

        final = outcome.response.content.strip()
        error = None

        if outcome.stop_reason in {"wall", "context", "timeout"}:
            error = f"budget:{outcome.stop_reason}"

        self.event_sink.emit(
            event=SubagentProgressEvent(
                run_id=self.run_id,
                index=self.index,
                kind="done",
                text=final,
                iteration=max(0, outcome.iterations - 1),
                elapsed=time.monotonic() - self.activity_start_time,
                model_label=self.model_id,
            )
        )
        return final, outcome.iterations, error


def _finalize_subagent(
    *,
    result: SubagentResult,
    task: SubagentTask,
    lease: WorkspaceLease | None,
    provisioner: WorkspaceProvisioner,
) -> None:
    """Finalize the workspace and preserve cleanup failures in the canonical result"""
    if lease is None:
        return

    result.branch = lease.branch
    result.worktree_path = str(lease.path)
    prompt = task.prompt

    if result.error:
        prompt = ""

    try:
        outcome = provisioner.finalize(lease=lease, prompt=prompt, failed=result.error is not None)
    except Exception as error:
        result.error = f"Workspace finalization failed: {type(error).__name__}: {error}"

        try:
            provisioner.release(lease=lease)
        except Exception as release_error:
            result.error += (
                f"\nWorkspace release failed: {type(release_error).__name__}: {release_error}"
            )

        return

    result.commit_sha = outcome.commit_sha
    result.commits_count = outcome.commits_count
    result.files_changed = list(outcome.files_changed)
    result.diff_stat = outcome.diff_stat
    result.has_changes = outcome.has_changes


async def run_api_subagents(
    *,
    tasks: list[SubagentTask],
    proof: str,
    default_provider_id: str,
    default_model_id: str,
    event_sink: EventSink,
    run_id: str,
    controls: list[SubagentControlPort],
    max_concurrency: int,
    leases: list[WorkspaceLease | None],
    project_root: str,
    provisioner: WorkspaceProvisioner,
    preset_service: AgentPresetService,
    scheduler: SubagentScheduler,
    store: SubagentStore,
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
) -> list[SubagentResult]:
    """Run dependency waves with required model, store, prompt, and execution services"""
    results: dict[int, SubagentResult] = {}
    max_context_tokens, max_wall_sec = subagent_budgets(task_count=len(tasks))
    semaphore = None

    if max_concurrency > 0:
        semaphore = asyncio.Semaphore(value=max_concurrency)

    async def record(*, result: SubagentResult) -> SubagentResult:
        """Finalize and persist one result before exposing it to successors"""
        _finalize_subagent(
            result=result,
            task=tasks[result.task_index],
            lease=leases[result.task_index],
            provisioner=provisioner,
        )
        await store.append(result=result, total=len(tasks))
        return result

    try:
        graph = scheduler.build_graph(tasks=tasks)
        waves = scheduler.waves(graph=graph)
    except ValueError as error:
        for index, task in enumerate(tasks):
            result = SubagentResult(
                task_index=index,
                response="",
                error=f"Dependency setup failed: {error}",
                phase=task.phase or "",
                label=task.label or "",
            )
            event_sink.emit(
                event=SubagentProgressEvent(
                    run_id=run_id, index=index, kind="error", text=result.error
                )
            )
            results[index] = await record(result=result)

        return list(results.values())

    async def run_one(*, runner: _ApiSubagentRunner, task: SubagentTask) -> SubagentResult:
        """Run one worker with cancellation, concurrency, and workspace cleanup"""
        emit_error = False

        try:
            if runner.control.cancel_requested:
                raise asyncio.CancelledError

            if semaphore is None:
                event_sink.emit(
                    event=SubagentProgressEvent(
                        run_id=run_id,
                        index=runner.index,
                        kind="started",
                        model_label=runner.model_id,
                    )
                )
                text, iterations, error = await runner.run()
            else:
                event_sink.emit(
                    event=SubagentProgressEvent(
                        run_id=run_id,
                        index=runner.index,
                        kind="queued",
                        model_label=runner.model_id,
                    )
                )

                async with semaphore:
                    event_sink.emit(
                        event=SubagentProgressEvent(
                            run_id=run_id,
                            index=runner.index,
                            kind="started",
                            model_label=runner.model_id,
                        )
                    )
                    text, iterations, error = await runner.run()
        except asyncio.CancelledError:
            text, iterations, error = "", runner.iterations, "interrupted"
            emit_error = True
        except Exception as exception:
            text, iterations, error = (
                "",
                runner.iterations,
                f"{type(exception).__name__}: {exception}",
            )
            emit_error = True

        result = SubagentResult(
            task_index=runner.index,
            response=text,
            iterations=iterations,
            error=error,
            elapsed=time.monotonic() - runner.activity_start_time,
            model_label=runner.model_id,
            phase=task.phase or "",
            label=task.label or "",
        )

        if emit_error:
            event_sink.emit(
                event=SubagentProgressEvent(
                    run_id=run_id,
                    index=runner.index,
                    kind="error",
                    text=error,
                    elapsed=result.elapsed,
                    model_label=runner.model_id,
                )
            )

        return await record(result=result)

    for wave in waves:
        jobs = []

        for index in wave.task_indexes:
            task = tasks[index]
            failed = [
                dependency
                for dependency in sorted(graph.dependencies[index])
                if results[dependency].error is not None
            ]

            if failed:
                error = (
                    f"dependency_failed:{','.join(str(dependency + 1) for dependency in failed)}"
                )
                result = SubagentResult(
                    task_index=index,
                    response="",
                    error=error,
                    phase=task.phase or "",
                    label=task.label or "",
                )
                event_sink.emit(
                    event=SubagentProgressEvent(
                        run_id=run_id, index=index, kind="error", text=error
                    )
                )
                results[index] = await record(result=result)
                continue

            preset = None

            if task.preset:
                preset = preset_service.load(name=task.preset)

            preset_model = None

            if preset is not None:
                preset_model = preset.model

            provider_id, model_id = resolve_subagent_task_model(
                requested_model=task.model,
                requested_provider=task.provider,
                preset_model=preset_model,
                role=task.role,
                model_route=task.model_route,
                default_provider_id=default_provider_id,
                default_model_id=default_model_id,
                routes=routes,
                providers=providers,
            )
            dependency_context = ""

            if task.include_dependency_context:
                dependency_context = scheduler.dependency_context(task=task, results=results)

            runner = _ApiSubagentRunner(
                index=index,
                prompt=task.prompt,
                provider_id=provider_id,
                model_id=model_id,
                proof=proof,
                event_sink=event_sink,
                run_id=run_id,
                control=controls[index],
                lease=leases[index],
                role=task.role,
                project_root=project_root,
                model_access=model_access,
                prompt_assembler=prompt_assembler_factory(
                    model=ModelSelection(provider_id=provider_id, model_id=model_id)
                ),
                prompt_builder=prompt_builder,
                build_system_extension=build_system_extension,
                catalog=catalog,
                executor=executor_factory(control=controls[index], role=task.role),
                store=store,
                dep_context=dependency_context,
                preset=preset,
                max_context_tokens=max_context_tokens,
                max_wall_sec=max_wall_sec,
                wave_size=len(wave.task_indexes),
                foreground_timeout_seconds=foreground_timeout_seconds,
                diagnostics=diagnostics,
            )
            job = asyncio.create_task(
                run_one(runner=runner, task=task), name=f"subagent-{index + 1}"
            )
            controls[index].bind_task(task=job)
            jobs.append((index, job))

        try:
            completed = await asyncio.gather(*(job for _index, job in jobs), return_exceptions=True)
        finally:
            for index, _job in jobs:
                controls[index].bind_task(task=None)

        for (index, _job), result in zip(jobs, completed, strict=True):
            if isinstance(result, BaseException):
                error = f"{type(result).__name__}: {result}"

                if isinstance(result, asyncio.CancelledError):
                    error = "interrupted"

                # A task can be cancelled before run_one executes at all.
                # There is then no worker-side progress event, and without
                # this notification the CLI keeps showing a queued worker.
                event_sink.emit(
                    event=SubagentProgressEvent(
                        run_id=run_id,
                        index=index,
                        kind="error",
                        text=error,
                    )
                )
                result = await record(
                    result=SubagentResult(
                        task_index=index,
                        response="",
                        error=error,
                        phase=tasks[index].phase or "",
                        label=tasks[index].label or "",
                    )
                )

            results[index] = result

    return [results[index] for index in range(len(tasks))]
