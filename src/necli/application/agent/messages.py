import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from necli.application.agent.file_changes import diff_file_states, format_changes_block
from necli.core.models.effects import ContextRetention
from necli.core.models.tools import ToolCall, ToolExecutionRecord, ToolResult
from necli.core.ports.result_cache import ResultCachePort

if TYPE_CHECKING:
    from necli.application.agent.context import AgentContext
    from necli.application.agent.project_stats import StepTracker


def _truncate(text: str, max_len: int = 50000, *, result_cache: ResultCachePort) -> str:
    """Replace the middle of oversized output with a cache expansion reference"""

    if max_len < 160 or len(text) <= max_len:
        return text

    result_id = result_cache.store(text=text)
    half_length = max_len // 2 - 80
    head = text[:half_length]
    tail = text[-half_length:]
    shown_length = len(head) + len(tail)
    return (
        head
        + f"\n\n... [{shown_length} of {len(text)} chars shown, {len(text) - shown_length} skipped — "
        + f'expand via call expand_tool_result {{"id": "{result_id}"}}] ...\n\n'
        + tail
    )


async def gather_proof(working_dir: str) -> str:
    """Build stable workspace metadata for a system prompt"""

    date_text = datetime.now().strftime("%a %b %d %Y").strip()
    return f"Working directory: {working_dir}\nToday's date: {date_text}"


MAX_PROXY_ERROR_RETRIES = 3
MAX_TRUNCATION_RETRIES = 3


def is_api_proxy_error(text: str) -> bool:
    """Identify proxy failures that warrant a continuation request"""

    if not text:
        return False

    normalized_text = text.strip().lower()

    if "request aborted" in normalized_text and "ask_proxy" in normalized_text:
        return True

    return (
        "http error" in normalized_text
        and ("502" in normalized_text or "503" in normalized_text or "524" in normalized_text)
        and "ask_proxy" in normalized_text
    )


def is_likely_truncated(text: str) -> bool:
    """Identify a likely token-limited response"""

    if len(text) < 45000:
        return False

    if text.count("```") % 2 != 0:
        return True

    return text.endswith(",")


async def _build_first_message_impl(
    user_text: str,
    history: list[dict] | None = None,
    session_dir: str | None = None,
    *,
    context: "AgentContext",
    format_context: Callable[..., str],
) -> str:
    """Combine initial-turn context with the user message"""

    parts: list[str] = []

    if session_dir:
        notes = context.session_notes.read(session_dir=Path(session_dir))

        if notes:
            parts.append("\n" + notes)

    if history:
        parts.append("\n" + format_context(history=history))

    skill_messages: list[str] = []

    if context.skills is not None:
        skill_messages = context.skills.consume_messages()

    if skill_messages:
        parts.append("\n" + "\n\n".join(skill_messages))

    parts.append("\n" + user_text)
    return "\n".join(parts).lstrip("\n")


async def build_first_message(
    user_text: str,
    history: list[dict] | None = None,
    session_dir: str | None = None,
    *,
    context: "AgentContext",
    format_context: Callable[..., str],
) -> str:
    """Record a span while building the initial-turn message"""

    with context.diagnostics.span(
        event_name="context.build", values={"message_type": "first_message"}
    ):
        return await _build_first_message_impl(
            user_text=user_text,
            history=history,
            session_dir=session_dir,
            context=context,
            format_context=format_context,
        )


def _result_dicts(results: list["ToolResult"], *, result_cache: ResultCachePort) -> list[dict]:
    """Convert tool results to message dictionaries with output truncation"""

    result_dicts: list[dict] = []

    for result in results:
        result_dict = result.to_dict()

        if result_dict.get("output") is None:
            result_dict["output"] = ""

        if not result_dict.get("full_content"):
            result_dict["output"] = _truncate(text=result_dict["output"], result_cache=result_cache)

        result_dict.pop("full_content", None)
        result_dicts.append(result_dict)

    return result_dicts


def build_structured_tool_results(
    results: list["ToolResult"], *, calls: list[ToolCall], round_index: int, context: "AgentContext"
) -> list[dict]:
    """Build native function-calling tool results with canonical execution metadata"""
    queues: dict[str, list[ToolCall]] = {}

    for call in calls:
        queues.setdefault(call.tool_name, []).append(call)

    structured: list[dict] = []

    for result in results:
        queue = queues.get(result.name, [])

        if not queue:
            raise ValueError(f"No matching tool call for result '{result.name}'")

        match_index = None

        for index, pending_call in enumerate(queue):
            if result.source_call_id:
                matches = pending_call.id == result.source_call_id
            else:
                matches = pending_call.command == result.command

            if matches:
                match_index = index
                break

        if match_index is None:
            if not result.source_call_id and len(queue) == 1:
                match_index = 0
            else:
                raise ValueError(f"No unambiguous tool call for result '{result.name}'")

        call = queue.pop(match_index)
        tool = context.tool_catalog.get(name=result.name)
        retention = ContextRetention.NORMAL

        if tool is not None:
            retention = tool.policy.context_retention

        record = ToolExecutionRecord(
            call=call,
            result=result,
            round_index=round_index,
            retention=retention,
        )
        structured.extend(_result_dicts(results=[result], result_cache=context.result_cache))
        structured[-1]["execution_record"] = record.to_dict()

    return structured


def _build_result_extras(
    working_dir: str | None = None,
    step_tracker: "StepTracker | None" = None,
    ctx: "AgentContext | None" = None,
) -> str:
    """Build external-file-change context after tool execution"""

    parts: list[str] = []
    extras_started_at = time.monotonic()
    file_system_duration = 0.0

    if ctx is not None and working_dir and step_tracker and step_tracker.file_states:
        try:
            file_system_started_at = time.monotonic()
            current_states = ctx.file_state.capture(
                working_dir=working_dir,
                paths=step_tracker.files_used,
            )
            own_paths: set[str] = set()

            for path in step_tracker.files_changed:
                absolute_path = path

                if not os.path.isabs(absolute_path):
                    absolute_path = os.path.join(working_dir, absolute_path)

                try:
                    own_paths.add(
                        os.path.relpath(
                            path=os.path.abspath(path=absolute_path),
                            start=working_dir,
                        ),
                    )
                except ValueError:
                    own_paths.add(os.path.abspath(path=absolute_path))

            changes = diff_file_states(
                old=step_tracker.file_states,
                new=current_states,
                own_paths=own_paths,
            )

            if changes:
                change_block = format_changes_block(changes=changes)

                if change_block:
                    parts.append(change_block)

            step_tracker.file_states.update(current_states)
            file_system_duration = time.monotonic() - file_system_started_at
        except Exception as error:
            ctx.diagnostics.record(
                level="DEBUG", event_name="workspace.capture.error", message=str(error), values={}
            )

    total_duration = time.monotonic() - extras_started_at

    if total_duration >= 0.25:
        ctx.diagnostics.record(
            level="WARNING",
            event_name="context.extras.slow",
            message="Slow result extras",
            values={"duration": total_duration, "file_system_duration": file_system_duration},
        )

    return "\n\n".join(parts)
