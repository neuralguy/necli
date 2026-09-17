"""Runs the background commit agent with restricted Git shell access

Constants:
    _MAX_COMMIT_AGENT_ITERATIONS - Limits model-and-tool rounds for one commit task
    _ALLOWED_GIT_SUBCOMMANDS - Names the Git subcommands available to the commit agent

Functions:
    _is_allowed_git_command - Validates a shell command against the commit agent Git policy
    _call_model - Sends the commit session history to the configured model
    _execute - Executes approved Git shell calls in the requested working directory
    _run_commit_agent_impl - Runs the commit agent model and tool loop
    run_commit_agent - Runs the commit agent and clears its logging context
"""

from __future__ import annotations

import asyncio
import shlex
import time
from collections.abc import Callable
from typing import Any

import tools
from agent.messages import gather_proof
from agent.sanitizer import sanitize_response
from agent.workspace import use_working_dir
from apis._retry import with_throttle_retry
from apis.agent_adapter import (
    ApiSession,
    _content_to_text,
    _ensure_tool_call_ids,
    close_pending_native_tool_calls,
)
from apis.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from apis.registry import get_provider
from apis.tool_schemas import get_tool_schemas
from config.logger import bind, info, logger, unbind
from prompts.commit_agent import COMMIT_AGENT_SYSTEM_EXTENSION, build_commit_task_prompt
from prompts.system import build_system_prompt
from tools.runtime.models import ToolCall
from tools.runtime.registry import execute_call
from tools.runtime.tool_calls import build_repeat_tool_notice, native_tool_calls_to_calls

_MAX_COMMIT_AGENT_ITERATIONS = 40
_ALLOWED_GIT_SUBCOMMANDS = {"add", "commit", "diff", "log", "rev-parse", "status"}


def _is_allowed_git_command(command: str) -> bool:
    """Validate one uncomposed Git command against the commit agent policy"""
    try:
        lexer = shlex.shlex(
            instream=command,
            posix=True,
            punctuation_chars=";&|<>",
        )
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False

    if len(tokens) < 2 or tokens[0] != "git" or tokens[1] not in _ALLOWED_GIT_SUBCOMMANDS:
        return False

    if any(token in {";", "&", "&&", "|", "||", "<", ">", "<<", ">>"} for token in tokens):
        return False

    if tokens[1] == "commit" and "--amend" in tokens[2:]:
        return False

    return "$(" not in command and "`" not in command and "\n" not in command


async def _call_model(
    session: ApiSession,
    provider_id: str,
    model_id: str,
    schemas: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Send the session history to the configured model with shell schemas"""
    llm = get_provider(provider_id=provider_id, model_id=model_id)

    if schemas:
        result = await with_throttle_retry(
            coro_factory=lambda: llm.ainvoke(
                messages=session.messages,
                tools=schemas,
                tool_choice="auto",
            )
        )
    else:
        result = await with_throttle_retry(
            coro_factory=lambda: llm.ainvoke(messages=session.messages)
        )

    raw_text = _content_to_text(getattr(result, "content", result))
    tool_calls = list(getattr(result, "tool_calls", []) or [])

    if tool_calls:
        return raw_text, _ensure_tool_call_ids(tool_calls)

    return raw_text, tool_calls


def _execute(calls: list[ToolCall], working_dir: str) -> list[tools.ToolResult]:
    """Execute approved Git shell calls in the requested working directory"""
    results: list[tools.ToolResult] = []

    with use_working_dir(path=working_dir):
        for call in calls:
            if call.tool_name != "shell" or not _is_allowed_git_command(command=call.command):
                results.append(
                    tools.ToolResult(
                        name=call.tool_name,
                        status="error",
                        output=(
                            "Commit agent is restricted to one git command per call and these "
                            f"subcommands only: {', '.join(sorted(_ALLOWED_GIT_SUBCOMMANDS))}"
                        ),
                        exit_code=1,
                        command=call.command,
                    )
                )

                continue

            try:
                results.append(execute_call(call=call))
            except Exception as error:
                logger.opt(exception=True).warning(
                    f"Commit-agent tool {call.tool_name} failed: {error}"
                )
                results.append(
                    tools.ToolResult(
                        name=call.tool_name,
                        status="error",
                        output=f"Tool failed: {type(error).__name__}: {error}",
                        exit_code=1,
                        command=call.command,
                    )
                )

    return results


async def _run_commit_agent_impl(
    provider_id: str,
    model_id: str,
    working_dir: str,
    hint: str = "",
    on_status: Callable[[str], None] | None = None,
) -> str:
    """Run the commit agent model and restricted tool loop"""
    bind(subagent="commit-agent")
    info(
        "commit_agent.start",
        provider=provider_id,
        model=model_id,
        working_dir=working_dir,
    )
    start_time = time.monotonic()
    session = ApiSession(provider_id=provider_id, model_id=model_id)
    proof = await gather_proof(working_dir=working_dir)
    system = (
        build_system_prompt(
            proof=proof,
            mode="agent",
            working_dir=working_dir,
        )
        + COMMIT_AGENT_SYSTEM_EXTENSION
    )
    schemas = [
        schema
        for schema in get_tool_schemas(mode="agent")
        if schema.get("function", {}).get("name") == "shell"
    ]
    session.messages.append(SystemMessage(content=system))
    session.messages.append(HumanMessage(content=build_commit_task_prompt(user_hint=hint)))

    raw_text = ""
    previous_executed: list[tuple[ToolCall, bool]] | None = None

    for iteration in range(1, _MAX_COMMIT_AGENT_ITERATIONS + 1):
        if on_status:
            on_status(f"iteration {iteration}")

        raw_text, native_calls = await _call_model(
            session=session,
            provider_id=provider_id,
            model_id=model_id,
            schemas=schemas,
        )
        raw_text = sanitize_response(text=raw_text)
        message_kwargs: dict[str, Any] = {"content": raw_text}

        if native_calls:
            message_kwargs["tool_calls"] = native_calls

        session.messages.append(AIMessage(**message_kwargs))
        calls = native_tool_calls_to_calls(native_calls=native_calls)
        repeat_tool_notice = build_repeat_tool_notice(
            previous_executed=previous_executed,
            calls=calls,
        )

        if not calls:
            info(
                "commit_agent.end",
                iterations=iteration,
                duration=time.monotonic() - start_time,
            )
            return raw_text.strip()

        results = await asyncio.to_thread(_execute, calls=calls, working_dir=working_dir)
        previous_executed = [
            (call, result.status == "ok") for call, result in zip(calls, results, strict=False)
        ]
        results_by_name: dict[str, list[tools.ToolResult]] = {}

        for result in results:
            results_by_name.setdefault(result.name, []).append(result)

        for native_call in native_calls:
            name = native_call.get("name") or "shell"
            results_for_name = results_by_name.get(name, [])

            if results_for_name:
                result = results_for_name.pop(0)
                content = result.output
                content_length = len(content)

                if content_length > 20000:
                    marker = f"\n... [{content_length} chars total, truncated] ...\n"
                    available = 20000 - len(marker)
                    head_length = available // 2
                    tail_length = available - head_length
                    content = f"{content[:head_length]}{marker}{content[-tail_length:]}"

                if result.status == "error":
                    content = f"[error exit={result.exit_code}]\n{content}"
            else:
                content = f"No result for {name}"

            session.messages.append(
                ToolMessage(
                    content=content,
                    tool_call_id=native_call.get("id") or "",
                    name=name,
                )
            )

        if repeat_tool_notice:
            session.messages.append(HumanMessage(content=repeat_tool_notice))

    logger.warning(f"commit-agent stopped after {_MAX_COMMIT_AGENT_ITERATIONS} iterations")
    return f"[Commit agent stopped after {_MAX_COMMIT_AGENT_ITERATIONS} iterations]"


async def run_commit_agent(
    provider_id: str,
    model_id: str,
    working_dir: str,
    hint: str = "",
    on_status: Callable[[str], None] | None = None,
) -> str:
    """Run the commit agent and clear its logging context when it finishes"""
    try:
        return await _run_commit_agent_impl(
            provider_id=provider_id,
            model_id=model_id,
            working_dir=working_dir,
            hint=hint,
            on_status=on_status,
        )
    except asyncio.CancelledError:
        close_pending_native_tool_calls()
        raise
    finally:
        unbind("subagent")
