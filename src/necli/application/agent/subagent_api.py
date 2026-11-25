from __future__ import annotations

import asyncio
import copy
import re
import shlex
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.subagents.scheduler import SubagentScheduler, subagent_budgets
from necli.application.agent.subagents.changes import TaskChanges
from necli.application.agent.subagents.contracts import FinalAnswerGuard
from necli.application.agent.subagents.format import expand_scout_ranges
from necli.application.agent.subagents.integration_review import assess_integration_review
from necli.application.agent.subagents.roles import role_has_tool, verification_check_tool
from necli.application.agent.loop_kernel import LoopPolicy, LoopStop, ModelToolLoop, RunBudget, RunProfile, ToolCatalogView
from necli.application.context_pruner import prune_messages
from necli.application.model_routes import ModelRouteResolver
from necli.application.presets.service import AgentPresetService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.providers.service import ProviderService
from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.agent_events import SubagentProgressEvent, SubagentWorkerRegistered
from necli.core.models.provider_messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.models.workspace import WorkspaceLease
from necli.core.ports.cancellation import SubagentControlPort
from necli.core.ports.events import EventSink
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.subagents import SubagentStore
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import WorkspaceProvisioner

MODEL_CALL_TIMEOUT_SEC = 240.0


def _is_git_shell_command(command: str) -> bool:
    """Reject direct and quoted Git invocations in worker shell commands.

    A shell preflight is only a defense in depth. Arbitrary interpreters can
    execute Git indirectly; the role instructions must forbid that as well.
    """
    return re.search(r"(?<![\w])git(?![\w])", command, flags=re.IGNORECASE) is not None


def _safe_merge_git_command(command: str, *, read_only: bool = False) -> bool:
    """Allow inspection or integration operations without shell expansion or history rewriting"""
    if any(token in command for token in ("\n", "\r", ";", "&", "|", "`", "$", ">", "<", "(", ")")):
        return False

    try:
        parts = shlex.split(s=command)
    except ValueError:
        return False

    if len(parts) < 2 or parts[0] != "git":
        return False

    operation = parts[1]
    arguments = parts[2:]

    if read_only and operation in {"merge", "commit", "add"}:
        return False

    if operation == "merge":
        return (
            len(arguments) == 3
            and arguments[:2] == ["--no-ff", "--no-edit"]
            and arguments[2].startswith("subagent/")
            and not any(token in arguments[2] for token in ("..", "~", "^", ":", "\\", "*", "?", "["))
        )

    if operation == "commit":
        return arguments == ["--no-edit"] or (
            len(arguments) == 2 and arguments[0] == "-m" and bool(arguments[1].strip())
        )

    allowed_options = {
        "status": {"--short", "-s", "--porcelain", "--porcelain=v1", "--porcelain=v2", "--branch", "-b"},
        "diff": {"--stat", "--name-only", "--name-status", "--cached", "--staged", "--check", "--no-color", "--no-ext-diff", "--no-textconv", "--diff-filter=U", "-U0"},
        "add": {"-A", "--all", "-u", "--update"},
        "log": {"--oneline", "--graph", "--decorate", "--all", "--no-color"},
        "show": {"--stat", "--name-only", "--name-status", "--oneline", "--no-color", "--no-ext-diff", "--no-textconv"},
        "rev-parse": {"--verify", "--short", "--quiet", "-q"},
        "merge-base": {"--is-ancestor", "--all"},
        "ls-files": {"--unmerged", "-u", "--stage", "-s", "--cached", "--modified", "--deleted"},
    }

    if operation not in allowed_options:
        return False

    paths_only = False

    for argument in arguments:
        if argument == "--" and not paths_only:
            paths_only = True
            continue

        if argument.startswith("-") and not paths_only:
            if argument not in allowed_options[operation]:
                return False

            continue

        if operation == "status" and not paths_only:
            return False

        if operation == "add" or paths_only:
            path = Path(argument)

            if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
                return False

    return True


def resolve_subagent_model(
    *, requested: str | None, requested_provider: str | None,
    default_provider_id: str, default_model_id: str,
    routes: ModelRouteResolver, providers: ProviderService,
) -> tuple[str, str]:
    """Resolve an explicit query against the selected provider before global lookup"""
    if not requested or not requested.strip():
        route = routes.effective_route(kind="helper", main_provider=default_provider_id, main_model=default_model_id)
        return route.provider_id, route.model_id

    query = requested.strip()
    query_lower = query.lower()
    provider_id = (requested_provider or default_provider_id).strip()
    home = providers.get_provider(provider_id=provider_id)

    if home is not None and home.enabled:
        for model in home.models:
            if model.model_id.lower() == query_lower or model.display_name.lower() == query_lower:
                return provider_id, model.model_id

        matches = [model.model_id for model in home.models if query_lower in model.model_id.lower() or query_lower in model.display_name.lower()]

        if len(matches) == 1:
            return provider_id, matches[0]

    if requested_provider:
        return provider_id, query

    found = providers.resolve_model(query=query)

    if found is not None:
        return found

    return default_provider_id, query


def resolve_subagent_task_model(
    *, requested_model: str | None, requested_provider: str | None,
    preset_model: str | None, role: str | None, model_route: str | None,
    default_provider_id: str, default_model_id: str,
    routes: ModelRouteResolver, providers: ProviderService,
) -> tuple[str, str]:
    """Resolve explicit task and preset overrides before route and role defaults"""
    if requested_model == "default":
        requested_model = None

    if requested_provider == "default":
        requested_provider = None

    requested = requested_model or preset_model

    if not requested_model and preset_model == "main":
        return default_provider_id, default_model_id

    if requested:
        return resolve_subagent_model(
            requested=requested, requested_provider=requested_provider,
            default_provider_id=default_provider_id, default_model_id=default_model_id,
            routes=routes, providers=providers,
        )

    if model_route == "main" or role not in ("scout", "implement", "verify"):
        return default_provider_id, default_model_id

    return resolve_subagent_model(
        requested=None, requested_provider=None, default_provider_id=default_provider_id,
        default_model_id=default_model_id, routes=routes, providers=providers,
    )


class _ApiSubagentRunner:
    """Execute one auxiliary session using required injected collaborators"""

    def __init__(
        self, *, index: int, prompt: str, provider_id: str, model_id: str,
        proof: str, event_sink: EventSink, run_id: str, control: SubagentControlPort,
        lease: WorkspaceLease | None, role: str, project_root: str,
        model_access: ModelAccess, prompt_assembler: PromptContextAssembler,
        prompt_builder: PromptBuilder, build_system_extension: Callable[..., str],
        catalog: ToolCatalog, executor: ToolExecutor, store: SubagentStore,
        foreground_timeout_seconds: float, diagnostics: DiagnosticSink,
        dep_context: str = "", brief: str = "", goal_items: tuple[tuple[str, str], ...] = (),
        preset=None, allowed_verify_cwds: tuple[str, ...] = (), max_context_tokens: int = 500_000,
        max_wall_sec: float = 3600.0, wave_size: int = 1, effort: str = "default", code: bool = False,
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
        self.brief = brief
        self.goal_items = goal_items
        self.preset = preset
        self.effort = effort
        self.code = code

        if self.effort == "default" and preset is not None:
            self.effort = preset.effort

        self.allowed_verify_cwds = frozenset(str(Path(folder).resolve()) for folder in allowed_verify_cwds)
        self.max_context_tokens = max_context_tokens
        self.max_wall_sec = max_wall_sec
        self.wave_size = wave_size
        self.iterations = 0
        self._last_input_tokens = 0
        self._spent_tokens = 0
        self._active_iteration = 0
        self.activity_start_time = time.monotonic()
        self.messages: list[BaseMessage] = []
        self.changes = TaskChanges(root=Path(self.working_dir))
        self.files_changed: set[str] = set()
        self.observed_checks = 0
        self._usage_sequence = 0
        self.emit_terminal_event = True

    def _build_system_prompt(self) -> str:
        """Build the prompt for the assigned workspace without scratch filesystem access"""
        context = self.prompt_assembler.assemble_subagent(
            working_dir=self.working_dir,
        )
        preset_name = ""
        preset_body = ""
        branch = None

        if self.preset is not None:
            preset_name = self.preset.name

            if not self.preset.system:
                preset_body = self.preset.body

        if self.lease is not None:
            branch = self.lease.branch

        extension = self.build_system_extension(
            working_dir=self.working_dir, branch=branch, preset_name=preset_name,
            preset_body=preset_body, dependency_context=self.dep_context,
            wave_size=self.wave_size, brief=self.brief, goal_items=self.goal_items, role=self.role,
            foreground_timeout_seconds=self.foreground_timeout_seconds, code=self.code,
        )
        return f"{self.prompt_builder.build(context=context)}\n\n{extension}"

    def _tools_schema(self) -> list[dict]:
        """Select role-enabled planning schemas without registry registration access"""
        schemas = []

        for descriptor in self.catalog.descriptors(mode=AgentMode.PLANNING):
            if not role_has_tool(role=self.role, name=descriptor.name, preset=self.preset):
                continue

            parameters = copy.deepcopy(x=dict(descriptor.input_schema))

            if self.role == "verify" and descriptor.category == "process" and self.allowed_verify_cwds:
                parameters.setdefault("properties", {})["cwd"] = {
                    "type": "string", "description": "Absolute path to an authorized dependency worktree"
                }

            if descriptor.policy.background_capable:
                parameters.get("properties", {}).pop("background", None)
                required = parameters.get("required", [])

                if "background" in required:
                    required.remove("background")

            schemas.append({"type": "function", "function": {
                "name": descriptor.name, "description": descriptor.description, "parameters": parameters,
            }})

        return schemas

    def _pruned_messages(self) -> list[BaseMessage]:
        """Return the conversation with obsolete blocks removed"""
        messages, _stats = prune_messages(messages=self.messages, diagnostics=self.diagnostics)
        return messages

    def _track_usage(self, usage) -> None:
        """Record model usage and emit response usage facts"""
        self.event_sink.emit(event=SubagentProgressEvent(
            run_id=self.run_id, index=self.index, kind="usage", iteration=self._usage_sequence,
            usage=usage, model_label=self.model_id,
        ))
        self._usage_sequence += 1

        if isinstance(usage, dict):
            input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or 0
            self._last_input_tokens = int(input_tokens)
            self._spent_tokens += int(usage.get("total_tokens") or int(input_tokens) + int(output_tokens))

    async def _call_model(self) -> tuple[str, list[dict]]:
        """Request one streamed response from the injected model access"""
        def on_chunk(text: str) -> None:
            """Emit one streamed text chunk"""
            self.event_sink.emit(event=SubagentProgressEvent(
                run_id=self.run_id, index=self.index, kind="chunk", text=text,
                iteration=self.iterations - 1, model_label=self.model_id,
            ))

        response = await self.model_access.request(
            selection=ModelSelection(provider_id=self.provider_id, model_id=self.model_id),
            messages=self._pruned_messages(), tools=self._tools_schema(),
            on_chunk=on_chunk, event_sink=self.event_sink,
            generation_options={"reasoning_effort": self.effort},
        )
        self._track_usage(usage=response.usage_metadata)
        return response.content, response.tool_calls

    async def _call_model_with_timeout(self) -> tuple[str, list[dict]]:
        """Bound one model request without replaying exhausted provider retries"""
        return await asyncio.wait_for(fut=self._call_model(), timeout=MODEL_CALL_TIMEOUT_SEC)

    async def _execute_tool_calls(self, *, calls: list[ToolCall]) -> list[ToolResult]:
        """Execute permitted calls through the injected workspace-bound executor"""
        results = []
        available = {descriptor.name: descriptor for descriptor in self.catalog.descriptors(mode=AgentMode.PLANNING)}

        for call in calls:
            if self.control.cancel_requested:
                break

            descriptor = available.get(call.tool_name)

            if descriptor is None or not role_has_tool(role=self.role, name=call.tool_name, preset=self.preset):
                results.append(ToolResult(name=call.tool_name, status="error", output=f"Tool '{call.tool_name}' is not available for subagents", exit_code=1, command=call.command))
                continue

            if descriptor.category == "process" and _is_git_shell_command(command=call.args.get("command", "")):
                if self.role == "verify":
                    allowed = _safe_merge_git_command(command=call.args.get("command", ""), read_only=True)
                else:
                    allowed = (
                        self.role == "merge" and self.lease is not None
                        and Path(self.working_dir).resolve() == self.lease.path.resolve()
                        and _safe_merge_git_command(command=call.args.get("command", ""))
                    )

                if not allowed:
                    results.append(ToolResult(name=call.tool_name, status="error", output="Git is restricted to read-only verify operations and safe merge-role operations", exit_code=1, command=call.command))
                    continue

            if descriptor.policy.background_capable:
                call.args["background"] = False

            execution_dir = Path(self.working_dir)
            if descriptor.category == "process" and "cwd" in call.args:
                requested_dir = call.args.pop("cwd")
                if (self.role != "verify" or not isinstance(requested_dir, str)
                        or not Path(requested_dir).is_absolute()
                        or str(Path(requested_dir).resolve()) not in self.allowed_verify_cwds):
                    results.append(ToolResult(
                        name=call.tool_name, status="error", exit_code=1,
                        output="cwd is only available to verify for authorized dependency worktrees",
                        command=call.command,
                    ))
                    continue
                execution_dir = Path(requested_dir)

            self.changes.before_tool(call, writable=descriptor.policy.streamed_write_capable)
            if descriptor.category != "control":
                self.event_sink.emit(event=SubagentProgressEvent(run_id=self.run_id, index=self.index, kind="tool_started", call=call, iteration=self.iterations - 1, model_label=self.model_id))

            start = time.monotonic()

            try:
                result = await self.executor.execute(call=call, working_directory=execution_dir)
            except Exception as error:
                result = ToolResult(name=call.tool_name, status="error", output=f"Tool crashed: {type(error).__name__}: {error}", exit_code=1, command=call.command)

            for effect in result.effects:
                if effect.metadata.get("resource_type") == "filesystem" and effect.kind in {"create", "modify", "delete"}:
                    path = Path(effect.resource)

                    if not path.is_absolute():
                        path = execution_dir / path

                    self.files_changed.add(str(path.absolute()))

            results.append(result)

            if self.role == "verify" and verification_check_tool(call.tool_name) and result.status == "ok":
                self.observed_checks += 1
            if descriptor.category != "control":
                self.event_sink.emit(event=SubagentProgressEvent(run_id=self.run_id, index=self.index, kind="tool_finished", call=call, result=result, elapsed=time.monotonic() - start, iteration=self.iterations - 1, model_label=self.model_id))

        return results

    @staticmethod
    def _truncate_tool_output(text: str, limit: int = 30000) -> str:
        """Truncate oversized output while retaining both ends"""
        if len(text) <= limit:
            return text

        half = limit // 2
        return text[:half] + f"\n... [{len(text)} chars, truncated] ...\n" + text[-half:]

    def _append_tool_results_native(self, *, tool_calls: list[dict], results: list[ToolResult]) -> None:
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

            self.messages.append(ToolMessage(content=content, tool_call_id=call.get("id") or "", name=name))

    async def run(self) -> tuple[str, int, str | None]:
        """Initialize the prompt and execute the common model loop"""
        self.messages.append(SystemMessage(content=self._build_system_prompt()))
        self.messages.append(HumanMessage(content=self.prompt))
        return await self._run_kernel()

    async def _run_kernel(self, *, enforce_role_contract: bool = True) -> tuple[str, int, str | None]:
        """Adapt the auxiliary session to the common model and tool loop"""
        runner = self

        class Adapter:
            """Adapt auxiliary model, execution, and conversation operations"""

            async def request(self, *, schemas: list[dict], iteration: int):
                """Request one response and preserve repeated timeout facts"""
                runner.iterations = iteration
                runner._active_iteration = iteration

                try:
                    text, native_calls = await runner._call_model_with_timeout()
                except (asyncio.TimeoutError, TimeoutError):
                    return LoopStop(reason="timeout")

                return AIMessage(content=sanitize_response(text=text), tool_calls=native_calls)

            async def execute(self, *, calls: list[ToolCall]) -> list[ToolResult]:
                """Execute tools and restore execution state on immediate cancellation"""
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

            def append_assistant_only(self, *, response: AIMessage) -> None:
                """Supply bounded correction feedback for malformed final responses"""
                runner.messages.append(HumanMessage(content=guard.pending_message))

            def append_tool_results(self, *, native_calls: list[dict], results: list[ToolResult], calls: list[ToolCall]) -> None:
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
                runner.event_sink.emit(event=SubagentProgressEvent(run_id=runner.run_id, index=runner.index, kind="iteration", iteration=iteration - 1, model_label=runner.model_id))
                return None

            def should_continue(self, *, response: AIMessage, calls: list[ToolCall]) -> bool:
                """Continue after tools or recoverable final-answer violations."""
                if guard is not None:
                    return guard.should_continue(text=response.content, called_tools=bool(calls))

                return bool(calls)

            def after_tools(self, *, response: AIMessage, calls: list[ToolCall], results: list[ToolResult]):
                """Continue after appending executed tool results"""
                return None

        guard = None

        if enforce_role_contract:
            goal_ids = None

            if runner.role == "verify":
                goal_ids = [criterion_id for criterion_id, _ in runner.goal_items]

            guard = FinalAnswerGuard(role=runner.role, goal_ids=goal_ids, code=runner.code)

        adapter = Adapter()

        try:
            outcome = await ModelToolLoop().run(
                profile=RunProfile(name="subagent", model=adapter, executor=adapter, policy=Policy(), conversation=adapter),
                catalog=ToolCatalogView(get_schemas=self._tools_schema), budget=RunBudget(max_iterations=None),
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            if self.emit_terminal_event:
                self.event_sink.emit(event=SubagentProgressEvent(run_id=self.run_id, index=self.index, kind="error", text=message, iteration=max(0, self._active_iteration - 1), elapsed=time.monotonic() - self.activity_start_time, model_label=self.model_id))
            return "", self.iterations, message

        final = outcome.response.content.strip()
        error = None

        if outcome.stop_reason in {"wall", "context", "timeout"}:
            error = f"budget:{outcome.stop_reason}"
        elif guard is not None and guard.failed_reason:
            error = guard.failed_reason

        if self.role == "scout" and self.code:
            final = await expand_scout_ranges(
                text=final, executor=self.executor, working_directory=Path(self.working_dir),
            )

        if self.emit_terminal_event:
            kind = "done"

            if error:
                kind = "error"

            self.event_sink.emit(event=SubagentProgressEvent(run_id=self.run_id, index=self.index, kind=kind, text=error or final, iteration=max(0, outcome.iterations - 1), elapsed=time.monotonic() - self.activity_start_time, model_label=self.model_id))
        return final, outcome.iterations, error


def _finalize_subagent(*, result: SubagentResult, task: SubagentTask, lease: WorkspaceLease | None, provisioner: WorkspaceProvisioner) -> None:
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
            result.error += f"\nWorkspace release failed: {type(release_error).__name__}: {release_error}"

        return

    result.commit_sha = outcome.commit_sha
    result.commits_count = outcome.commits_count
    result.files_changed = list(outcome.files_changed)
    result.diff_stat = outcome.diff_stat
    result.has_changes = outcome.has_changes


async def run_api_subagents(
    *, tasks: list[SubagentTask], proof: str, default_provider_id: str,
    default_model_id: str, event_sink: EventSink, run_id: str,
    controls: list[SubagentControlPort], max_concurrency: int,
    leases: list[WorkspaceLease | None], project_root: str,
    provisioner: WorkspaceProvisioner, preset_service: AgentPresetService,
    scheduler: SubagentScheduler, store: SubagentStore, model_access: ModelAccess,
    routes: ModelRouteResolver, providers: ProviderService,
    prompt_assembler_factory: Callable[..., PromptContextAssembler],
    prompt_builder: PromptBuilder, build_system_extension: Callable[..., str],
    catalog: ToolCatalog, executor_factory: Callable[..., ToolExecutor],
    foreground_timeout_seconds: float, diagnostics: DiagnosticSink,
    merge_dependencies: Callable[[list[WorkspaceLease], list[SubagentResult]], Awaitable[WorkspaceLease]] | None = None,
    auxiliary_leases: list[WorkspaceLease] | None = None,
    allocate_worker_index: Callable[[], int] | None = None,
) -> list[SubagentResult]:
    """Run dependency waves with required model, store, prompt, and execution services"""
    results: dict[int, SubagentResult] = {}
    next_worker_index = len(tasks)
    next_review_slot = 2000
    automatic_presets = {role: preset_service.load(name=role) for role in ("scout", "verify")}
    automatic_workers: dict[int, list[_ApiSubagentRunner]] = {}

    if auxiliary_leases is None:
        auxiliary_leases = []

    # Resolve legacy direct-call presets once, before the first awaited wave.
    # API tasks normally carry the immutable snapshot taken during validation.
    run_presets = []
    for task in tasks:
        preset = task.preset_snapshot
        if preset is None and task.preset:
            preset = preset_service.load(name=task.preset)
        if task.preset and (preset is None or preset.name != task.preset or preset.base != task.role):
            raise ValueError(f"Preset {task.preset!r} is unavailable or has changed base role")
        run_presets.append(preset)
    max_context_tokens, max_wall_sec = subagent_budgets(task_count=len(tasks))
    semaphore = None

    if max_concurrency > 0:
        semaphore = asyncio.Semaphore(value=max_concurrency)

    async def record(*, result: SubagentResult) -> SubagentResult:
        """Capture workspace changes and persist final state before successors run."""
        lease = leases[result.task_index]
        if lease is not None:
            # The infrastructure provisioner owns Git. Worker tool snapshots
            # cover new untracked files; Git covers tracked and staged changes.
            read_ranges = getattr(provisioner, "changed_ranges", None)
            if callable(read_ranges):
                git_ranges = read_ranges(lease=lease)
                if isinstance(git_ranges, dict):
                    result.changed_ranges.update(git_ranges)
        if tasks[result.task_index].role == "verify" and lease is not None:
            try:
                for source_index in (dependency - 1 for dependency in tasks[result.task_index].depends_on):
                    if tasks[source_index].role != "implement" or leases[source_index] is None:
                        continue
                    if provisioner.has_uncommitted_changes(lease=leases[source_index]):
                        result.error = f"Verifier modified implementation worktree of task {source_index + 1}"
                        result.status = "error"
                        break
            except Exception as exc:
                result.error = f"Verification workspace inspection failed: {exc}"
                result.status = "error"
        if lease is not None:
            result.branch = lease.branch
            result.worktree_path = str(lease.path)
            try:
                # An invalid final answer still leaves useful code to verify and
                # merge. Runtime/API errors are not silently committed.
                outcome = provisioner.checkpoint(
                    lease=lease, prompt=tasks[result.task_index].prompt,
                    failed=(result.status not in {"ok", "failed"}
                            or tasks[result.task_index].role == "verify"),
                )
                result.commit_sha = outcome.commit_sha
                result.commits_count = outcome.commits_count
                result.files_changed = list(outcome.files_changed)
                result.diff_stat = outcome.diff_stat
                result.has_changes = outcome.has_changes
                if tasks[result.task_index].role == "verify" and outcome.has_changes:
                    result.error = "Verifier modified its read-only workspace"
                    result.status = "error"
            except Exception as exc:
                result.error = f"Workspace checkpoint failed: {type(exc).__name__}: {exc}"
                result.status = "error"
        await store.append(result=result, total=len(tasks))
        return result

    try:
        graph = scheduler.build_graph(tasks=tasks)
        waves = scheduler.waves(graph=graph)
    except ValueError as error:
        for index, task in enumerate(tasks):
            result = SubagentResult(task_index=index, response="", error=f"Dependency setup failed: {error}", status="error", phase=task.phase or "", label=task.label or "")
            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=index, kind="error", text=result.error))
            results[index] = await record(result=result)

        return list(results.values())

    def auxiliary_worker(*, parent: _ApiSubagentRunner, role: str, prompt: str) -> _ApiSubagentRunner:
        """Create an automatic worker with independent conversation and role settings"""
        nonlocal next_worker_index
        preset = automatic_presets[role]
        preset_model = None

        if preset is not None:
            preset_model = preset.model

        provider_id, model_id = resolve_subagent_task_model(
            requested_model=None, requested_provider=None, preset_model=preset_model,
            role=role, model_route=None, default_provider_id=default_provider_id,
            default_model_id=default_model_id, routes=routes, providers=providers,
        )
        index = next_worker_index

        if allocate_worker_index is not None:
            index = allocate_worker_index()

        worker = _ApiSubagentRunner(
            index=index, prompt=prompt, provider_id=provider_id, model_id=model_id,
            proof=proof, event_sink=event_sink, run_id=run_id, control=parent.control,
            lease=parent.lease, role=role, project_root=project_root, model_access=model_access,
            prompt_assembler=prompt_assembler_factory(), prompt_builder=prompt_builder,
            build_system_extension=build_system_extension, catalog=catalog,
            executor=executor_factory(control=parent.control, role=role, preset=preset), store=store,
            dep_context=parent.dep_context, brief=parent.brief, goal_items=parent.goal_items,
            preset=preset, code=role == "scout", max_context_tokens=max_context_tokens,
            max_wall_sec=max_wall_sec, wave_size=parent.wave_size,
            foreground_timeout_seconds=foreground_timeout_seconds, diagnostics=diagnostics,
        )
        next_worker_index += 1
        automatic_workers.setdefault(parent.index, []).append(worker)
        event_sink.emit(event=SubagentWorkerRegistered(
            run_id=run_id, index=worker.index, label=f"{role}: {tasks[parent.index].label or parent.index + 1}",
            role=role, phase=tasks[parent.index].phase or "", model_label=model_id,
            prompt=prompt, control=parent.control, parent_index=parent.index,
        ))
        return worker

    async def execute_implementation(*, runner: _ApiSubagentRunner, task: SubagentTask, reports: list[str]) -> tuple[str, int, str | None]:
        """Run reconnaissance and bounded repair rounds without resetting either conversation"""
        nonlocal next_review_slot

        if task.role != "implement":
            return await runner.run()

        event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="waiting", text="Waiting for scout"))
        scout = auxiliary_worker(parent=runner, role="scout", prompt=task.prompt)
        event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=scout.index, kind="started", model_label=scout.model_id))
        context, _, scout_error = await scout.run()

        if scout_error:
            return "", 0, f"scout failed: {scout_error}"

        automatic_workers[runner.index].remove(scout)
        await store.append(result=SubagentResult(task_index=scout.index, response=context, model_label=scout.model_id, label="Automatic scout"), total=len(tasks))
        runner.prompt += f"\n\nSCOUT SOURCE CONTEXT\n{context}\nImplement from the supplied source without repeating the investigation"
        runner.emit_terminal_event = False
        event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="resumed", model_label=runner.model_id))
        text, iterations, error = await runner.run()

        if not task.check or error:
            return text, iterations, error

        verifier = auxiliary_worker(parent=runner, role="verify", prompt=task.prompt)
        verifier.dep_context += f"\nAutomatic scout source context:\n{context}"
        verifier.emit_terminal_event = False
        rounds = 2

        if verifier.preset is not None:
            rounds = verifier.preset.check_rounds

        for round_index in range(rounds):
            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="waiting", text="Waiting for verification"))

            if runner.lease is not None:
                provisioner.checkpoint(lease=runner.lease, prompt=task.prompt, failed=False)
                review = provisioner.create_integration_review(source=runner.lease, slot=next_review_slot)
                next_review_slot += 1
                auxiliary_leases.append(review)
                verifier.lease = review
                verifier.working_dir = str(review.path)
                verifier.changes = TaskChanges(root=review.path)

            changed_ranges = runner.changes.report()

            if runner.lease is not None:
                changed_ranges.update(provisioner.changed_ranges(lease=runner.lease))

            feedback = (
                f"Verification round {round_index + 1}/{rounds}\n"
                f"Current workspace: {verifier.working_dir}\n"
                f"Implementation result:\n{text}\n"
                f"Changed ranges: {changed_ranges}\n"
                "Independently check every acceptance criterion against the current code. Do not modify code"
            )
            verifier.observed_checks = 0
            event_kind = "started"

            if round_index > 0:
                event_kind = "resumed"

            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=verifier.index, kind=event_kind, model_label=verifier.model_id))

            if round_index == 0:
                verifier.prompt += f"\n\n{feedback}"
                verdict, _, verify_error = await verifier.run()
            else:
                verifier.messages.append(HumanMessage(content=feedback))
                verifier.messages[0] = SystemMessage(content=verifier._build_system_prompt())
                verdict, _, verify_error = await verifier._run_kernel()

            reports.append(verdict)
            await store.append(result=SubagentResult(task_index=verifier.index, response="\n\n".join(reports), model_label=verifier.model_id, label="Automatic verification"), total=len(tasks))

            if verify_error:
                return text, iterations, f"verification failed: {verify_error}"

            passed, reason = assess_integration_review(response=verdict, criteria=runner.goal_items, observed_checks=verifier.observed_checks)

            if runner.lease is not None and provisioner.has_uncommitted_changes(lease=runner.lease):
                return text, iterations, "verification failed: verifier modified implementation worktree"

            if verifier.lease is not None and provisioner.has_uncommitted_changes(lease=verifier.lease):
                passed = False
                reason = "Verifier modified its read-only workspace"

            if passed:
                event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=verifier.index, kind="done", text=verdict))
                return text, iterations, None

            if round_index + 1 == rounds:
                event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=verifier.index, kind="error", text=verdict))
                return text, iterations, f"verification failed: {reason}"

            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=verifier.index, kind="waiting", text="Waiting for implementation fixes"))
            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="resumed"))
            runner.messages.append(HumanMessage(content=f"Fix the verifier findings against the original acceptance criteria:\n{verdict}\nRuntime assessment: {reason}"))
            text, iterations, error = await runner._run_kernel()

            if error:
                return text, iterations, error

        raise RuntimeError("Verification requires a positive check_rounds setting")

    async def run_one(*, runner: _ApiSubagentRunner, task: SubagentTask) -> SubagentResult:
        """Run one worker with cancellation, concurrency, and workspace cleanup"""
        emit_error = False
        reports: list[str] = []

        try:
            if runner.control.cancel_requested:
                raise asyncio.CancelledError

            if semaphore is None:
                event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="started", model_label=runner.model_id))
                text, iterations, error = await execute_implementation(runner=runner, task=task, reports=reports)
            else:
                event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="queued", model_label=runner.model_id))

                async with semaphore:
                    event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="started", model_label=runner.model_id))
                    text, iterations, error = await execute_implementation(runner=runner, task=task, reports=reports)
        except asyncio.CancelledError:
            text, iterations, error = "", runner.iterations, "interrupted"
            emit_error = True
        except Exception as exception:
            text, iterations, error = "", runner.iterations, f"{type(exception).__name__}: {exception}"
            emit_error = True

        status = "failed" if error and error.startswith("invalid_final_answer:") else ("error" if error else "ok")
        result = SubagentResult(
            task_index=runner.index, response=text, iterations=iterations, error=error,
            status=status, changed_ranges=runner.changes.report(),
            files_changed=sorted(runner.files_changed),
            elapsed=time.monotonic() - runner.activity_start_time,
            model_label=runner.model_id, phase=task.phase or "", label=task.label or "",
            verification_reports=reports,
        )

        if task.role == "implement" and not emit_error:
            kind = "done"

            if error:
                kind = "error"

            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind=kind, text=error or text, elapsed=result.elapsed, model_label=runner.model_id))

        if emit_error:
            event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=runner.index, kind="error", text=error, elapsed=result.elapsed, model_label=runner.model_id))

        if error:
            for worker in automatic_workers.get(runner.index, []):
                event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=worker.index, kind="error", text=error, model_label=worker.model_id))

        return await record(result=result)

    for wave in waves:
        jobs = []

        for index in wave.task_indexes:
            task = tasks[index]
            blocked = [
                dependency for dependency in sorted(graph.dependencies[index])
                if results[dependency].status in {"error", "skipped"}
                or (results[dependency].status == "failed" and tasks[dependency].role != "implement")
            ]

            if blocked:
                error = f"dependency_failed:{','.join(str(dependency + 1) for dependency in blocked)}"
                result = SubagentResult(task_index=index, response="", error=error, status="skipped", phase=task.phase or "", label=task.label or "")
                event_sink.emit(event=SubagentProgressEvent(run_id=run_id, index=index, kind="error", text=error))
                results[index] = await record(result=result)
                continue

            preset = run_presets[index]

            preset_model = None

            if preset is not None:
                preset_model = preset.model

            provider_id, model_id = resolve_subagent_task_model(
                requested_model=task.model, requested_provider=task.provider, preset_model=preset_model,
                role=task.role, model_route=task.model_route, default_provider_id=default_provider_id,
                default_model_id=default_model_id, routes=routes, providers=providers,
            )
            dependency_context = ""

            dependency_context = scheduler.dependency_context(task=task, results=results, tasks=tasks)
            goal_items = tuple((f"{index + 1}.{number}", criterion) for number, criterion in enumerate(task.acceptance, start=1))

            if task.role == "verify":
                sources = [(dependency, tasks[dependency - 1]) for dependency in task.depends_on
                           if tasks[dependency - 1].role == "implement"]
                sources.append((index + 1, task))
                goal_items = tuple(
                    (f"{number}.{criterion_index}", criterion)
                    for number, source in sources
                    for criterion_index, criterion in enumerate(source.acceptance, start=1)
                )

            verify_worktrees: tuple[str, ...] = ()
            if leases[index] is not None:
                implementation_dependencies = [
                    dependency for dependency in sorted(graph.dependencies[index])
                    if tasks[dependency].role == "implement"
                ]
                source_leases = [leases[dependency] for dependency in implementation_dependencies]
                if source_leases:
                    try:
                        if merge_dependencies is not None and len(source_leases) > 1:
                            integration = await merge_dependencies(
                                source_leases, [results[dep] for dep in implementation_dependencies],
                            )
                            leases[index] = provisioner.inherit(
                                lease=leases[index], predecessors=[integration],
                            )
                        else:
                            leases[index] = provisioner.inherit(
                                lease=leases[index], predecessors=source_leases,
                            )
                    except Exception as exc:
                        message = f"dependency_workspace_failed: {type(exc).__name__}: {exc}"
                        failure = SubagentResult(
                            task_index=index, response="", error=message, status="error",
                            phase=task.phase or "", label=task.label or "",
                        )
                        event_sink.emit(event=SubagentProgressEvent(
                            run_id=run_id, index=index, kind="error", text=message,
                        ))
                        results[index] = await record(result=failure)
                        continue
                    if task.role == "verify":
                        verify_worktrees = tuple(str(source.path) for source in source_leases)
                        dependency_context += (
                            "\n\nVerification workspace (integrated predecessors): " +
                            str(leases[index].path) +
                            "\nIndividual implementation worktrees: " +
                            "; ".join(
                                f"task {number + 1}: branch {source.branch}, worktree {source.path}"
                                for number, source in zip(implementation_dependencies, source_leases, strict=True)
                            )
                        )

            runner = _ApiSubagentRunner(
                index=index, prompt=task.prompt, provider_id=provider_id, model_id=model_id,
                proof=proof, event_sink=event_sink, run_id=run_id, control=controls[index],
                lease=leases[index], role=task.role, project_root=project_root, model_access=model_access,
                prompt_assembler=prompt_assembler_factory(),
                prompt_builder=prompt_builder, build_system_extension=build_system_extension,
                catalog=catalog, executor=executor_factory(control=controls[index], role=task.role, preset=preset), store=store,
                dep_context=dependency_context, brief=task.brief, goal_items=goal_items,
                preset=preset, allowed_verify_cwds=verify_worktrees, effort=task.effort, code=task.code,
                max_context_tokens=max_context_tokens,
                max_wall_sec=max_wall_sec, wave_size=len(wave.task_indexes),
                foreground_timeout_seconds=foreground_timeout_seconds, diagnostics=diagnostics,
            )
            job = asyncio.create_task(run_one(runner=runner, task=task), name=f"subagent-{index + 1}")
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
                event_sink.emit(event=SubagentProgressEvent(
                    run_id=run_id, index=index, kind="error", text=error,
                ))
                result = await record(result=SubagentResult(task_index=index, response="", error=error, status="error", phase=tasks[index].phase or "", label=tasks[index].label or ""))

            results[index] = result

    return [results[index] for index in range(len(tasks))]
