"""Runs API-backed subagents with isolated sessions and optional worktrees.

Constants:
    _IMPLEMENTER_BLOCKED_TOOLS - Names tools unavailable to implementer subagents
    _READ_ONLY_SUBAGENT_TOOLS - Names tools available to scout and verifier subagents

Classes:
    _ApiSubagentRunner - Executes one subagent session
        __init__ - Initializes the subagent session and execution state
        _build_system_prompt - Builds the system prompt for the assigned workspace
        _tools_schema - Returns tool schemas available to the subagent
        _pruned_messages - Returns the current conversation with obsolete blocks pruned
        _track_usage - Records model usage and forwards it to the display buffer
        _call_model - Sends one streamed model request and returns its text and tool calls
        _append_assistant - Stores an assistant message in the session
        _execute_tool_calls - Executes tool calls in the assigned workspace
        _truncate_tool_output - Truncates an oversized tool result while retaining both ends
        _append_tool_results_native - Stores native tool results as tool messages
        run - Runs model and tool iterations until completion or failure

Functions:
    resolve_subagent_model - Resolves a requested model against the active provider first and falls back to the configured helper
    resolve_subagent_task_model - Resolves explicit model overrides and role-based main or helper routes
    _commit_message_for - Builds a worktree commit message from a task prompt
    _copy_git_metadata - Copies worktree metadata onto a subagent result
    _finalize_subagent - Commits or summarizes and cleans up a subagent worktree
    run_api_subagents - Schedules and runs API-backed subagent tasks
"""

from __future__ import annotations

import asyncio
import copy
import os
import time

import tools
from agent.sanitizer import sanitize_response
from agent.subagent_git import (
    WorktreeHandle,
    cleanup_worktree,
    commit_worktree,
    summarize_changes,
    summarize_worktree_changes,
)
from agent.subagents.models import SubagentResult
from agent.subagents.presets import PresetRepository
from agent.subagents.scheduler import SubagentScheduler, subagent_budgets
from agent.workspace import get_working_dir, use_working_dir
from apis._context_pruner import prune_messages
from apis._retry import stream_with_throttle_retry
from apis.agent_adapter import (
    ApiSession,
    _content_to_text,
    _ensure_tool_call_ids,
)
from apis.helper_models import effective_route
from apis.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from apis.registry import get_definitions, get_provider, resolve_api_model
from apis.tool_schemas import get_tool_schemas
from config import READ_ONLY_TOOLS
from config.i18n import format_duration
from config.logger import bind, info, logger, unbind
from config.ui import ui
from prompts.subagents import build_subagent_system_extension
from prompts.system import build_system_prompt
from tools.runtime.cancellation import use_cancellation_scope
from tools.runtime.registry import execute_call
from tools.runtime.tool_calls import native_tool_calls_to_calls
from ui.agent.subagent_view import SubagentBuffer

MODEL_CALL_TIMEOUT_SEC = 240.0


_IMPLEMENTER_BLOCKED_TOOLS = frozenset(
    {"plan", "poll", "subagent", "skill", "memory"}
)
_READ_ONLY_SUBAGENT_TOOLS = READ_ONLY_TOOLS.union({"shell"})


def resolve_subagent_model(
    requested: str | None,
    default_provider_id: str,
    default_model_id: str,
) -> tuple[str, str]:
    """Resolve a requested model against the default provider before global lookup, defaulting to the configured helper"""
    if not requested or not requested.strip():
        route = effective_route(
            kind="helper",
            main_provider=default_provider_id,
            main_model=default_model_id,
        )

        return route.provider_id, route.model_id

    q = requested.strip()
    q_lower = q.lower()

    home = get_definitions().get(default_provider_id)
    if home and home.enabled:
        for m in home.models:
            if m.id.lower() == q_lower or m.display_name.lower() == q_lower:
                return (default_provider_id, m.id)
        sub_matches = [
            m.id
            for m in home.models
            if q_lower in m.id.lower() or q_lower in m.display_name.lower()
        ]
        if len(sub_matches) == 1:
            return (default_provider_id, sub_matches[0])

    found = resolve_api_model(q)
    if found:
        return found

    logger.warning(
        f"Subagent model '{q}' not resolved, falling back to "
        f"provider={default_provider_id} model_id='{q}'"
    )
    return default_provider_id, q


def resolve_subagent_task_model(
    requested_model: str | None,
    preset_model: str | None,
    role: str | None,
    model_route: str | None,
    default_provider_id: str,
    default_model_id: str,
) -> tuple[str, str]:
    """Resolve task and preset overrides before explicit routes and role defaults"""
    requested = requested_model or preset_model

    if requested:
        return resolve_subagent_model(
            requested=requested,
            default_provider_id=default_provider_id,
            default_model_id=default_model_id,
        )

    if model_route == "main" or (model_route in (None, "auto") and role == "verifier"):
        return default_provider_id, default_model_id

    return resolve_subagent_model(
        requested=None,
        default_provider_id=default_provider_id,
        default_model_id=default_model_id,
    )


class _ApiSubagentRunner:
    """Execute one API-backed subagent session"""

    def __init__(
        self,
        index: int,
        prompt: str,
        provider_id: str,
        model_id: str,
        proof: str,
        buffer: SubagentBuffer | None,
        status_cb,
        handle: WorktreeHandle,
        role: str,
        dep_context: str = "",
        preset=None,
        project_root: str = "",
        run_dir: str = "",
        max_context_tokens: int = 500_000,
        max_wall_sec: float = 3600.0,
        wave_size: int = 1,
    ) -> None:
        """Initialize the subagent session and execution state"""
        self.role = role

        self.index = index
        self.prompt = prompt
        self.provider_id = provider_id
        self.model_id = model_id
        self.proof = proof
        self.buffer = buffer
        self.status_cb = status_cb
        self.handle = handle
        if handle is not None:
            self.working_dir = handle.path
        else:
            self.working_dir = project_root or get_working_dir()
        self.preset = preset
        self.dep_context = dep_context
        self.project_root = project_root or self.working_dir
        self.run_dir = run_dir
        self.max_context_tokens = max_context_tokens
        self.max_wall_sec = max_wall_sec
        self.wave_size = max(1, int(wave_size))
        self._last_input_tokens = 0
        self._spent_tokens = 0

        self.activity_start_time = time.monotonic()

        self.session = ApiSession(provider_id, model_id)

    def _build_system_prompt(self) -> str:
        """Build the system prompt for the assigned workspace"""
        proof = self.proof
        if "Working directory:" in proof:
            lines = proof.splitlines()
            for i, ln in enumerate(lines):
                if ln.startswith("Working directory:"):
                    lines[i] = f"Working directory: {self.working_dir}"
                    break
            proof = "\n".join(lines)

        base = build_system_prompt(
            proof=proof,
            mode="agent",
            working_dir=self.working_dir,
            for_subagent=True,
            project_dir=self.project_root,
        )
        preset_name = ""
        preset_body = ""
        if self.preset:
            preset_name = self.preset.name
            preset_body = self.preset.body

        branch = None
        if self.handle is not None:
            branch = self.handle.branch

        if self.run_dir:
            progress_path = os.path.join(self.run_dir, "progress.md")
            scratchpad_path = os.path.join(self.run_dir, "shared.md")
        else:
            progress_path = os.path.join(self.working_dir, "progress.md")
            scratchpad_path = os.path.join(self.working_dir, "shared.md")

        scratchpad_content = ""

        if os.path.isfile(scratchpad_path):
            with open(scratchpad_path, encoding="utf-8", errors="ignore") as scratchpad:
                scratchpad_content = scratchpad.read(8000).strip()

        mode_block = build_subagent_system_extension(
            working_dir=self.working_dir,
            branch=branch,
            preset_name=preset_name,
            preset_body=preset_body,
            dependency_context=self.dep_context,
            wave_size=self.wave_size,
            progress_path=progress_path,
            scratchpad_path=scratchpad_path,
            scratchpad_content=scratchpad_content,
            role=self.role,
        )

        return base + mode_block

    def _tools_schema(self) -> list[dict]:
        """Return tool schemas available to the subagent"""
        schemas = copy.deepcopy(get_tool_schemas("agent"))
        available = []
        for schema in schemas:
            function = schema.get("function", {})
            name = function.get("name")
            if self.role == "implementer":
                if name in _IMPLEMENTER_BLOCKED_TOOLS:
                    continue
            elif name not in _READ_ONLY_SUBAGENT_TOOLS:
                continue

            if name == "shell":
                parameters = function.get("parameters", {})
                parameters.get("properties", {}).pop("background", None)
                required = parameters.get("required")
                if isinstance(required, list) and "background" in required:
                    required.remove("background")

            if name == "memory":
                action = function["parameters"]["properties"]["action"]
                action["enum"] = ["list", "read"]

            available.append(schema)

        return available

    def _pruned_messages(self) -> list:
        """Return the current conversation with obsolete blocks pruned"""
        messages, stats = prune_messages(self.session.messages)
        if stats["pruned_blocks"]:
            logger.info(
                f"subagent {self.index + 1} context pruner: evicted "
                f"{stats['pruned_blocks']} block(s), saved ~{stats['saved_chars']} chars",
            )
        return messages

    def _track_usage(self, usage) -> None:
        """Record model usage and forward it to the display buffer"""
        if self.buffer:
            self.buffer.on_usage(usage)
        if isinstance(usage, dict):
            it = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            ot = usage.get("output_tokens") or usage.get("completion_tokens") or 0
            total = usage.get("total_tokens")
            try:
                self._last_input_tokens = int(it)
                if total:
                    self._spent_tokens += int(total)
                else:
                    self._spent_tokens += int(it) + int(ot)
            except (TypeError, ValueError):
                pass

    async def _call_model(self) -> tuple[str, list[dict]]:
        """Send one streamed model request and return its text and tool calls"""
        llm = get_provider(self.provider_id, self.model_id)
        tools_schema = self._tools_schema()
        tool_kwargs = {}
        if tools_schema:
            tool_kwargs = {"tools": tools_schema, "tool_choice": "auto"}

        def ignore_chunk(_text: str) -> None:
            """Discard a streamed chunk when no display buffer is available"""

        if self.buffer is not None:
            on_chunk = self.buffer.on_chunk
        else:
            on_chunk = ignore_chunk

        msgs = self._pruned_messages()
        final_chunk = await stream_with_throttle_retry(
            astream_factory=lambda: llm.astream(msgs, **tool_kwargs),
            on_chunk=on_chunk,
            on_tool_chunk=ignore_chunk,
        )
        raw_text = _content_to_text(getattr(final_chunk, "content", ""))
        tool_calls = list(getattr(final_chunk, "tool_calls", []) or [])
        if tool_calls:
            tool_calls = _ensure_tool_call_ids(tool_calls)
        self._track_usage(getattr(final_chunk, "usage_metadata", None))

        return raw_text, tool_calls

    async def _call_model_with_retry(self) -> tuple[str, list[dict]]:
        """Send one model request, retrying a single timed-out attempt silently"""
        try:
            return await asyncio.wait_for(
                self._call_model(),
                timeout=MODEL_CALL_TIMEOUT_SEC,
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "Subagent %d model call timed out (%.0fs), retrying once",
                self.index + 1,
                MODEL_CALL_TIMEOUT_SEC,
            )
            return await asyncio.wait_for(
                self._call_model(),
                timeout=MODEL_CALL_TIMEOUT_SEC,
            )

    def _append_assistant(self, raw_text: str, tool_calls: list[dict]) -> None:
        """Store an assistant message in the session"""
        kwargs = {"content": raw_text}
        if tool_calls:
            kwargs["tool_calls"] = tool_calls
        self.session.messages.append(AIMessage(**kwargs))

    def _execute_tool_calls(
        self,
        calls: list[tools.ToolCall],
    ) -> list[tools.ToolResult]:
        """Execute tool calls in the assigned workspace"""
        results = []
        cancel_scope = None
        if self.buffer:
            cancel_scope = self.buffer.cancel_scope
        with use_working_dir(self.working_dir), use_cancellation_scope(cancel_scope):
            for call in calls:
                if self.buffer is not None and self.buffer.cancel_requested:
                    break
                tool_blocked = False

                if self.role == "implementer":
                    tool_blocked = call.tool_name in _IMPLEMENTER_BLOCKED_TOOLS
                elif call.tool_name not in _READ_ONLY_SUBAGENT_TOOLS:
                    tool_blocked = True
                elif call.tool_name == "memory" and call.args.get("action") not in {"list", "read"}:
                    tool_blocked = True

                if tool_blocked:
                    results.append(
                        tools.ToolResult(
                            name=call.tool_name,
                            status="error",
                            output=f"Tool '{call.tool_name}' is not available for subagents.",
                            exit_code=1,
                            command=call.command,
                        )
                    )
                    continue

                if call.tool_name == "shell" and call.args:
                    call.args.pop("background", None)

                if self.buffer:
                    self.buffer.on_tool_start(call.tool_name, call.command, call.args)
                t0 = time.monotonic()
                try:
                    r = execute_call(call=call)
                except Exception as e:
                    logger.warning(
                        f"Subagent {self.index} tool {call.tool_name} crashed: {e}",
                        exc_info=True,
                    )
                    r = tools.ToolResult(
                        name=call.tool_name,
                        status="error",
                        output=f"Tool crashed: {type(e).__name__}: {e}",
                        exit_code=1,
                        command=call.command,
                    )
                elapsed = time.monotonic() - t0
                results.append(r)
                if self.buffer:
                    self.buffer.on_tool_done(
                        elapsed=elapsed,
                        error=(r.status == "error"),
                        output=r.output or "",
                    )
        return results

    @staticmethod
    def _truncate_tool_output(text: str, limit: int = 30000) -> str:
        """Truncate an oversized tool result while retaining both ends"""
        if len(text) <= limit:
            return text
        half = limit // 2
        return text[:half] + f"\n... [{len(text)} chars, truncated] ...\n" + text[-half:]

    def _append_tool_results_native(
        self,
        tool_calls: list[dict],
        results: list[tools.ToolResult],
    ) -> None:
        """Store native tool results as tool messages"""
        results_by_name = {}
        for r in results:
            results_by_name.setdefault(r.name, []).append(r)

        for tc in tool_calls:
            name = tc.get("name") or "shell"
            tc_id = tc.get("id") or ""
            bucket = results_by_name.get(name) or []
            r = None
            if bucket:
                r = bucket.pop(0)
            if r is None:
                content = f"No result for tool {name}."
            else:
                content = self._truncate_tool_output(r.output or "")
                if r.status == "error":
                    content = f"[error exit={r.exit_code}]\n{content}"
            self.session.messages.append(
                ToolMessage(
                    content=content,
                    tool_call_id=tc_id,
                    name=name,
                )
            )

    async def run(self) -> tuple[str, int, str | None]:
        """Run model and tool iterations until completion or failure"""
        bind(subagent=f"subagent-{self.index + 1}")
        info(
            "subagent.start",
            index=self.index,
            provider=self.provider_id,
            model=self.model_id,
        )

        iterations = 0
        try:
            self.session.messages.append(SystemMessage(content=self._build_system_prompt()))
            self.session.messages.append(HumanMessage(content=self.prompt))

            raw_text = ""
            while True:
                iterations += 1
                wall_elapsed = time.monotonic() - self.activity_start_time
                if wall_elapsed > self.max_wall_sec:
                    logger.warning(
                        "Subagent %s wall-clock budget exceeded (%.0fs > %.0fs) at iter %d — stopping",
                        self.index,
                        wall_elapsed,
                        self.max_wall_sec,
                        iterations,
                    )
                    final = raw_text.strip()
                    final = (
                        final
                        + "\n\n[Subagent stopped: wall-clock time budget exceeded "
                        + f"({format_duration(wall_elapsed)})]"
                    ).strip()
                    if self.buffer:
                        self.buffer.on_done(final)
                    info(
                        "subagent.end",
                        index=self.index,
                        iterations=iterations,
                        elapsed=wall_elapsed,
                        error="stopped: wall-clock budget exceeded",
                    )
                    unbind("subagent")
                    return (
                        final,
                        iterations,
                        "stopped: wall-clock budget exceeded (work likely incomplete)",
                    )
                ctx = self._last_input_tokens
                if ctx > self.max_context_tokens:
                    logger.warning(
                        "Subagent %s context too large (%d > %d) at iter %d "
                        "(cumulative billed: %d) — stopping",
                        self.index,
                        ctx,
                        self.max_context_tokens,
                        iterations,
                        self._spent_tokens,
                    )
                    final = raw_text.strip()
                    final = (final + "\n\n[Subagent stopped: context size limit reached]").strip()
                    if self.buffer:
                        self.buffer.on_done(final)
                    info(
                        "subagent.end",
                        index=self.index,
                        iterations=iterations,
                        elapsed=time.monotonic() - self.activity_start_time,
                        error="stopped: context size limit reached",
                    )
                    unbind("subagent")
                    return (
                        final,
                        iterations,
                        "stopped: context size limit reached (work likely incomplete)",
                    )

                self.status_cb(self.index, f"Iteration {iterations}")
                if self.buffer:
                    self.buffer.on_iteration(iterations - 1)

                try:
                    raw_text, native_tool_calls = await self._call_model_with_retry()
                except (asyncio.TimeoutError, TimeoutError):
                    logger.warning(
                        "Subagent %d model call timed out twice in a row at iter %d — stopping",
                        self.index + 1,
                        iterations,
                    )
                    final = raw_text.strip()
                    final = (
                        final + "\n\n[Subagent stopped: model calls timed out repeatedly]"
                    ).strip()
                    if self.buffer:
                        self.buffer.on_done(final)
                    info(
                        "subagent.end",
                        index=self.index,
                        iterations=iterations,
                        elapsed=time.monotonic() - self.activity_start_time,
                        error="stopped: model calls timed out repeatedly",
                    )
                    unbind("subagent")
                    return (
                        final,
                        iterations,
                        "stopped: model calls timed out repeatedly (work likely incomplete)",
                    )
                raw_text = sanitize_response(raw_text)
                self._append_assistant(raw_text, native_tool_calls)

                all_calls = native_tool_calls_to_calls(native_tool_calls)

                if not all_calls:
                    final = raw_text.strip()
                    if self.buffer:
                        self.buffer.on_done(final)
                    info(
                        "subagent.end",
                        index=self.index,
                        iterations=iterations,
                        elapsed=time.monotonic() - self.activity_start_time,
                        error=None,
                    )
                    unbind("subagent")
                    return final, iterations, None

                if self.buffer:
                    self.buffer.in_tool_thread = True
                try:
                    results = await asyncio.to_thread(
                        self._execute_tool_calls,
                        calls=all_calls,
                    )
                finally:
                    if self.buffer:
                        self.buffer.in_tool_thread = False
                if self.buffer and self.buffer.cancel_requested:
                    raise asyncio.CancelledError

                self._append_tool_results_native(native_tool_calls, results)

        except Exception as e:
            logger.warning(f"Subagent {self.index} API run failed: {e}", exc_info=True)
            err = f"{type(e).__name__}: {e}"
            if self.buffer:
                self.buffer.on_error(err)
            info(
                "subagent.end",
                index=self.index,
                iterations=iterations,
                elapsed=time.monotonic() - self.activity_start_time,
                error=err,
            )
            unbind("subagent")
            return "", iterations, err


def _commit_message_for(task_prompt: str) -> str:
    """Build a worktree commit message from a task prompt"""
    lines = task_prompt.strip().splitlines()
    first = ""

    if lines:
        first = lines[0]

    if len(first) > 80:
        first = first[:77] + "..."

    if first:
        return f"subagent: {first}"

    return "subagent: task"


def _copy_git_metadata(result, handle) -> None:
    """Copy worktree metadata onto a subagent result"""
    result.branch = handle.branch
    result.worktree_path = handle.path
    result.commit_sha = handle.commit_sha
    result.commits_count = handle.commits_count
    result.files_changed = list(handle.files_changed)
    result.diff_stat = handle.diff_stat
    result.has_changes = handle.has_changes


def _finalize_subagent(result, task, handle, project_root: str) -> None:
    """Commit or summarize and clean up a subagent worktree"""
    if handle is None:
        return
    try:
        if result.error:
            summarize_worktree_changes(handle)
            _copy_git_metadata(result, handle)
            if handle.has_changes:
                logger.warning(
                    "subagent_git: keeping failed subagent worktree with changes: %s",
                    handle.path,
                )
                return
        else:
            commit_worktree(handle=handle, message=_commit_message_for(task.prompt))
            summarize_changes(handle=handle, project_root=project_root)
            _copy_git_metadata(result, handle)
    except Exception as e:
        logger.warning(
            "subagent_git: finalize sub=%d failed: %s",
            handle.sub_idx + 1,
            e,
            exc_info=True,
        )
    try:
        cleanup_worktree(project_root=project_root, handle=handle)
    except Exception as e:
        logger.warning(
            "subagent_git: cleanup_worktree sub=%d failed: %s",
            handle.sub_idx + 1,
            e,
        )


async def run_api_subagents(
    tasks: list,
    proof: str,
    default_provider_id: str,
    default_model_id: str,
    buffers: list[SubagentBuffer],
    status_cb,
    handles: list,
    project_root: str,
    run_dir: str | None = None,
    isolate: bool = True,
    scheduler=None,
    progress_repository=None,
    preset_repository=None,
) -> list:
    """Schedule and run API-backed subagent tasks"""
    scheduler = scheduler or SubagentScheduler()
    try:
        graph = scheduler.build_graph(tasks)
        waves = [list(wave.task_indexes) for wave in scheduler.waves(graph)]
        dep_error = None
    except ValueError as error:
        waves, dep_error = [], str(error)
    results_by_index: dict[int, SubagentResult] = {}
    max_context_tokens, max_wall_sec = subagent_budgets(task_count=len(tasks))
    if dep_error:
        for b in buffers:
            if b.status not in ("done", "error"):
                b.on_error(f"Dependency setup failed: {dep_error}")
        results = [
            SubagentResult(
                task_index=i,
                response="",
                error=f"Dependency setup failed: {dep_error}",
                phase=getattr(task, "phase", "") or "",
                label=getattr(task, "label", "") or "",
            )
            for i, task in enumerate(tasks)
        ]
        for result, handle in zip(results, handles, strict=False):
            _finalize_subagent(
                result=result,
                task=tasks[result.task_index],
                handle=handle,
                project_root=project_root,
            )
            await progress_repository.append(result, len(tasks))
        return results

    try:
        max_conc = int(ui.get("subagent.max_concurrency", 12))
    except Exception:
        max_conc = 12
    sem = None
    if max_conc and max_conc > 0:
        sem = asyncio.Semaphore(value=max_conc)

    async def _run_one(runner, task, handle) -> SubagentResult:
        """Run, finalize, and record one subagent"""
        i = runner.index
        buf = runner.buffer
        try:
            if buf and buf.cancel_requested:
                raise asyncio.CancelledError
            if sem is None:
                if buf:
                    buf.on_start()
                raw = await runner.run()
            else:
                if buf:
                    buf.on_queued()
                async with sem:
                    if buf:
                        buf.on_start()
                    raw = await runner.run()
            text, iters, err = raw
            elapsed = 0.0
            if runner.buffer is not None:
                elapsed = runner.buffer.elapsed

            result = SubagentResult(
                task_index=i,
                response=text,
                iterations=iters,
                elapsed=elapsed,
                error=err,
                model_label=runner.model_id,
                phase=getattr(task, "phase", "") or "",
                label=getattr(task, "label", "") or "",
            )
        except asyncio.CancelledError:
            error = "Cancelled by user."
            if buf:
                buf.on_error(error)
            elapsed = 0.0
            if runner.buffer is not None:
                elapsed = runner.buffer.elapsed

            result = SubagentResult(
                task_index=i,
                response="",
                error=error,
                elapsed=elapsed,
                model_label=runner.model_id,
                phase=getattr(task, "phase", "") or "",
                label=getattr(task, "label", "") or "",
            )
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            if buf:
                buf.on_error(error)
            elapsed = 0.0
            if runner.buffer is not None:
                elapsed = runner.buffer.elapsed

            result = SubagentResult(
                task_index=i,
                response="",
                error=error,
                elapsed=elapsed,
                model_label=runner.model_id,
                phase=getattr(task, "phase", "") or "",
                label=getattr(task, "label", "") or "",
            )
        _finalize_subagent(
            result=result,
            task=task,
            handle=handle,
            project_root=project_root,
        )
        await progress_repository.append(result, len(tasks))
        return result

    for wave in waves:
        wave_jobs = []
        for i in wave:
            task = tasks[i]
            failed_dependencies = [
                dependency
                for dependency in sorted(graph.dependencies[i])
                if results_by_index[dependency].error is not None
            ]

            if failed_dependencies:
                dependency_numbers = ", ".join(str(index + 1) for index in failed_dependencies)
                error = f"Skipped: dependency subagent {dependency_numbers} failed"
                result = SubagentResult(
                    task_index=i,
                    response="",
                    error=error,
                    phase=task.phase or "",
                    label=task.label or "",
                )
                results_by_index[i] = result

                if i < len(buffers):
                    buffers[i].on_error(error=error)

                _finalize_subagent(
                    result=result,
                    task=task,
                    handle=handles[i],
                    project_root=project_root,
                )
                await progress_repository.append(result, len(tasks))
                continue

            preset = None
            preset_name = getattr(task, "preset", None)
            if preset_name:
                try:
                    repository = preset_repository or PresetRepository()
                    preset = repository.load(preset_name)
                    if preset is None:
                        logger.warning(
                            "subagent: preset '%s' not found (task %d), ignoring",
                            preset_name,
                            i + 1,
                        )
                except Exception:
                    logger.warning("subagent: load_preset failed", exc_info=True)

            preset_model = None

            if preset is not None:
                preset_model = preset.model

            provider_id, model_id = resolve_subagent_task_model(
                requested_model=task.model,
                preset_model=preset_model,
                role=task.role,
                model_route=task.model_route,
                default_provider_id=default_provider_id,
                default_model_id=default_model_id,
            )
            dep_ctx = scheduler.dependency_context(task, results_by_index)
            buffer = None
            if i < len(buffers):
                buffer = buffers[i]

            runner = _ApiSubagentRunner(
                index=i,
                prompt=task.prompt,
                provider_id=provider_id,
                model_id=model_id,
                proof=proof,
                buffer=buffer,
                status_cb=status_cb,
                handle=handles[i],
                dep_context=dep_ctx,
                preset=preset,
                project_root=project_root,
                run_dir=run_dir or "",
                max_context_tokens=max_context_tokens,
                max_wall_sec=max_wall_sec,
                wave_size=len(wave),
                role=task.role,
            )
            job = asyncio.create_task(
                _run_one(runner=runner, task=task, handle=handles[i]),
                name=f"subagent-{i + 1}",
            )
            if runner.buffer:
                def cancel_job(in_tool: bool, task=job) -> None:
                    """Cancel the subagent task after its active tool call completes"""
                    if not in_tool:
                        task.cancel()

                runner.buffer.bind_cancel(cancel_job)
            wave_jobs.append((i, task, runner.buffer, job))

        wave_results = await asyncio.gather(
            *(job for _i, _task, _buf, job in wave_jobs),
            return_exceptions=True,
        )
        for (i, task, buf, _job), raw in zip(wave_jobs, wave_results, strict=True):
            if buf:
                buf.bind_cancel(None)
            if isinstance(raw, BaseException):
                logger.warning("subagent: wave coro crashed: %s", raw, exc_info=raw)
                error = f"{type(raw).__name__}: {raw}"
                if isinstance(raw, asyncio.CancelledError):
                    error = "Cancelled by user."
                if buf and buf.status not in ("done", "error"):
                    buf.on_error(error)
                elapsed = 0.0
                if buf is not None:
                    elapsed = buf.elapsed

                raw = SubagentResult(
                    task_index=i,
                    response="",
                    error=error,
                    elapsed=elapsed,
                    phase=getattr(task, "phase", "") or "",
                    label=getattr(task, "label", "") or "",
                )
                _finalize_subagent(
                    result=raw,
                    task=task,
                    handle=handles[i],
                    project_root=project_root,
                )
                await progress_repository.append(raw, len(tasks))
            results_by_index[raw.task_index] = raw

    return [
        results_by_index.get(i)
        or SubagentResult(
            task_index=i,
            response="",
            error="Subagent produced no result.",
            phase=getattr(tasks[i], "phase", "") or "",
            label=getattr(tasks[i], "label", "") or "",
        )
        for i in range(len(tasks))
    ]
