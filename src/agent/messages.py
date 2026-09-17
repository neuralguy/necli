"""Build model messages and tool-result context for agent rounds

Functions:
    _truncate - Replaces the middle of oversized tool output with a cached expansion reference
    gather_proof - Builds stable workspace metadata for a system prompt
    is_api_proxy_error - Identifies proxy failures that warrant a continuation request
    is_likely_truncated - Identifies a likely token-limited response
    _build_first_message_impl - Combines initial-turn context with the user message
    build_first_message - Records a span while building the initial-turn message
    _result_dicts - Converts tool results to message dictionaries with output truncation
    build_structured_tool_results - Builds native function-calling tool results
    _build_result_extras - Builds active-plan and external-file-change context after tool execution
"""

import os
import time
from datetime import datetime
from typing import TYPE_CHECKING

from agent.fs_watcher import capture_file_states, diff_file_states, format_changes_block
from config.logger import log_span, logger
from prompts.context import format_active_plan_context, format_conversation_context
from session.notes import format_session_notes_block
from skills import consume_pending_messages
from tools.runtime.result_cache import current_result_cache

if TYPE_CHECKING:
    from agent.context import AgentContext
    from agent.planner import Plan
    from agent.project_stats import StepTracker
    from tools.runtime.models import ToolResult


def _truncate(text: str, max_len: int = 50000) -> str:
    """Replace the middle of oversized output with a cache expansion reference"""

    if max_len < 160 or len(text) <= max_len:
        return text

    result_id = current_result_cache().store(text=text)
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

    try:
        date_text = datetime.now().strftime("%a %b %d %Y").strip()
        return "\n".join(
            [
                f"Working directory: {working_dir}",
                f"Today's date: {date_text}",
            ],
        )
    except Exception as error:
        logger.opt(exception=True).debug(f"Proof collection failed: {error}")
        return f"(proof collection failed: {error})"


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
    working_dir: str,
    history: list[dict] | None = None,
    plan: "Plan | None" = None,
    session_dir: str | None = None,
) -> str:
    """Combine initial-turn context with the user message"""

    parts: list[str] = []

    if plan and plan.steps and not plan.is_complete:
        parts.append("\n" + format_active_plan_context(plan=plan.render_for_context()))

    if session_dir:
        try:
            notes = format_session_notes_block(session_dir=session_dir)

            if notes:
                parts.append("\n" + notes)
        except Exception as error:
            logger.opt(exception=True).debug(f"Session notes load failed: {error}")

    if history:
        parts.append("\n" + format_conversation_context(history=history))

    skill_messages = consume_pending_messages()

    if skill_messages:
        parts.append("\n" + "\n\n".join(skill_messages))

    parts.append("\n" + user_text)
    return "\n".join(parts).lstrip("\n")


async def build_first_message(
    user_text: str,
    working_dir: str,
    history: list[dict] | None = None,
    plan: "Plan | None" = None,
    session_dir: str | None = None,
) -> str:
    """Record a span while building the initial-turn message"""

    with log_span("context.build", message_type="first_message"):
        return await _build_first_message_impl(
            user_text=user_text,
            working_dir=working_dir,
            history=history,
            plan=plan,
            session_dir=session_dir,
        )


def _result_dicts(results: list["ToolResult"]) -> list[dict]:
    """Convert tool results to message dictionaries with output truncation"""

    result_dicts: list[dict] = []

    for result in results:
        result_dict = result.to_dict()

        if result_dict.get("output") is None:
            result_dict["output"] = ""

        if not result_dict.get("full_content"):
            result_dict["output"] = _truncate(text=result_dict["output"])

        result_dict.pop("full_content", None)
        result_dicts.append(result_dict)

    return result_dicts


def build_structured_tool_results(results: list["ToolResult"]) -> list[dict]:
    """Build native function-calling tool results"""

    return _result_dicts(results=results)


def _build_result_extras(
    plan: "Plan | None" = None,
    working_dir: str | None = None,
    step_tracker: "StepTracker | None" = None,
    ctx: "AgentContext | None" = None,
) -> str:
    """Build active-plan and external-file-change context after tool execution"""

    parts: list[str] = []
    extras_started_at = time.monotonic()
    file_system_duration = 0.0

    if plan and plan.steps and not plan.is_complete:
        parts.append(plan.render_for_context())

    if ctx is not None and working_dir and step_tracker and step_tracker.file_states:
        try:
            file_system_started_at = time.monotonic()
            current_states = capture_file_states(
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
            logger.opt(exception=True).debug(f"File-system watcher failed: {error}")

    total_duration = time.monotonic() - extras_started_at

    if total_duration >= 0.25:
        logger.warning(
            f"Slow result extras: total={total_duration:.3f}s fs={file_system_duration:.3f}s",
        )

    return "\n\n".join(parts)
