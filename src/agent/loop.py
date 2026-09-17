"""Runs headless and interactive agent response loops

Constants:
    _MAX_STOP_HOOK_CONTINUES - Limits continuations requested by Stop hooks

Functions:
    stop_background_subagent_tasks - Cancels subagent tasks owned by an agent context
    _clean_for_save - Removes reasoning and plan progress before session persistence
    _native_calls_json - Serializes executable native calls for session persistence
    _native_results_payload - Formats tool results for native session persistence
    _with_interrupt_marker - Adds the persisted interruption notice to a response
    _handle_hard_interrupt - Persists and finalizes a hard-interrupted response
    _is_raw_reasoning_only_response - Reports whether a response contains only reasoning
    _refresh_agent_status - Refreshes the interactive status presentation
    _partition_background_results - Separates shell task notifications from other background results
    _collect_image_paths - Collects existing images from tool results
    _tool_call_identity - Builds a stable identity for tool-call deduplication
    _dedupe_tool_calls - Removes duplicate tool calls while preserving order
    _schedule_system_prompt_count - Counts system-prompt tokens off the event loop
    _emit_autoprune_statuses - Renders static status lines for applied context pruning features
    _stream_send - Streams one model request and collects its response data
    _send_via_api - Sends one non-streaming model request for headless execution
    _run_user_prompt_hooks - Runs UserPromptSubmit hooks before a model request
    _hook_api_route - Returns the active provider and model identifiers for hooks
    _fire_stop_hooks - Runs Stop hooks and returns their continuation state
    _run_agent_impl - Runs the headless agent loop
    run_agent - Runs the headless agent loop with cancellation handling
    _execute_subagent_call - Executes or schedules a subagent tool call
    run_agent_interactive - Runs an interactive agent turn with telemetry
    _run_agent_interactive_impl - Runs the interactive agent response loop
"""

import asyncio
import json
import os
import time
from collections import Counter
from pathlib import Path

import config
import tools
from agent.context import (
    AgentContext,
    get_current_context,
    set_current_context,
)
from agent.events import (
    ModelResponseReceived,
    PlanUpdated,
    StatusChanged,
    StreamChunkReceived,
    dispatch_event,
)
from agent.executor import execute_and_show_async
from agent.messages import (
    _build_result_extras,
    _truncate,
    build_first_message,
)
from agent.messages import (
    build_structured_tool_results as _build_structured_tool_results,
)
from agent.messages import (
    gather_proof as _gather_proof,
)
from agent.messages import (
    is_api_proxy_error as _is_api_proxy_error,
)
from agent.messages import (
    is_likely_truncated as _is_likely_truncated,
)
from agent.planner import load_plan_file, strip_plan_progress
from agent.sanitizer import sanitize_response, strip_reasoning_tags
from agent.stream import LiveStream, StreamEarlyAbort
from agent.subagents.presets import PresetRepository
from agent.telemetry import TurnStats, end_round, end_turn, start_round, start_turn
from config.i18n import t as tr
from config.logger import error, info, log_tool_call, logger
from prompts.context import (
    INCOMPLETE_RESPONSE_CONTINUATION,
    TOKEN_LIMIT_CONTINUATION,
    append_interrupt_notice,
    build_stop_hook_continuation,
    format_background_results,
    format_conversation_context,
)
from prompts.system import build_system_prompt
from session.tokens import count_tokens
from tools.runtime.arg_validation import validate_and_normalize
from tools.runtime.background import drain_finished_results
from tools.runtime.models import BackgroundTaskNotification, ToolCall, ToolResult
from tools.runtime.registry import build_blocked_result, is_tool_allowed
from tools.runtime.tool_calls import build_repeat_tool_notice, native_tool_calls_to_calls

# Сильные ссылки нужны до завершения: asyncio loop не обязан удерживать
# fire-and-forget Task. Готовые задачи сами удаляются callback'ом.
_MAX_STOP_HOOK_CONTINUES = 3

async def stop_background_subagent_tasks(ctx: AgentContext | None = None) -> None:
    """Cancel and join subagent tasks owned by one agent context."""
    owner = ctx or get_current_context()
    if owner is None:
        return
    tasks = list(owner.background_tasks)
    owner.background_tasks.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _clean_for_save(text: str) -> str:
    """Remove reasoning and plan progress before session persistence"""
    return strip_plan_progress(strip_reasoning_tags(text))

def _native_calls_json(native_calls: list[dict] | None) -> str:
    """Serialize native tool calls for a persisted tool-call message"""
    calls = [
        {
            "name": tc.get("name") or "shell",
            "args": tc.get("args"),
        }
        for tc in native_calls or []
    ]
    return json.dumps(calls, ensure_ascii=False)


def _native_results_payload(results: list[dict]) -> str:
    """Build the flat tool-result payload restored into provider tool messages"""
    parts = []

    for d in results:
        cmd = d.get("command") or d.get("name") or "tool"
        header = f"$ {cmd}"
        if d.get("exit_code"):
            header += f" [exit {d['exit_code']}]"
        parts.append(f"{header}\n{d.get('output', '')}".rstrip())
    return "\n\n".join(parts)


def _with_interrupt_marker(content: str) -> str:
    """Добавляет маркер остановки к ответу ассистента, если его ещё нет.

    Маркер живёт в тексте сохранённого сообщения (а не во флаге ctx), поэтому
    переживает reset_interrupt() и виден модели в истории на следующем ходу.
    """
    return append_interrupt_notice(content=content or "")


def _handle_hard_interrupt(session, full_response, model, last_usage) -> str:
    """Жёсткая остановка (Ctrl+C дважды → CancelledError): сохраняем частичный
    ответ модели с маркером прерывания, чтобы он не потерялся и модель на
    следующем ходу понимала, что её остановили."""
    ctx = get_current_context()
    if ctx is not None:
        ctx.tool_cancel_scope = None
    try:
        if session is not None:
            partial = _clean_for_save(full_response or "").strip()
            session.add_assistant_message(
                _with_interrupt_marker(partial),
                model=model or "",
                usage=last_usage or {},
            )
    except Exception:
        logger.debug("save partial on hard interrupt failed", exc_info=True)
    try:
        from apis.agent_adapter import close_pending_native_tool_calls

        close_pending_native_tool_calls()
    except Exception:
        logger.debug(
            "close pending native calls after hard interrupt failed", exc_info=True
        )
    try:
        from agent.working import finish_working_round

        finish_working_round(get_current_context(), force=True)
    except Exception:
        logger.debug("finish Working after interrupt failed", exc_info=True)
    return "[Interrupted]"


def _is_raw_reasoning_only_response(text: str, reasoning_content: str) -> bool:
    """Report whether the provider returned reasoning without a response"""
    return bool((reasoning_content or "").strip() and not _clean_for_save(text).strip())


def _refresh_agent_status(ctx: AgentContext | None) -> None:
    """Обновить статус-панель над вводом после действия агента.

    Хук ставит интерактивный цикл; вне интерактива (headless, тесты) он None,
    и вызов — дешёвый no-op.
    """
    if ctx is None or ctx.refresh_status is None:
        return
    try:
        ctx.refresh_status()
    except Exception:
        logger.debug("status refresh failed", exc_info=True)


def _partition_background_results(
    results: list[ToolResult | BackgroundTaskNotification],
) -> tuple[str, list[BackgroundTaskNotification]]:
    """Separate shell task notifications from other background results"""
    notifications = [
        result
        for result in results
        if isinstance(result, BackgroundTaskNotification)
    ]
    outputs = [
        _truncate(result.output)
        for result in results
        if isinstance(result, ToolResult) and result.output
    ]

    if outputs:
        notice = format_background_results(outputs=outputs)
    else:
        notice = ""

    return notice, notifications


def _collect_image_paths(results: list[tools.ToolResult]) -> list[Path]:
    """Collect existing image paths from tool results"""
    paths = []
    for r in results:
        if r.image_path and r.image_path.exists():
            paths.append(r.image_path)
        for p in r.image_paths or []:
            if p and p.exists():
                paths.append(p)
    return paths


def _tool_call_identity(call: tools.ToolCall) -> tuple[str, str]:
    """Build a stable identity for tool-call deduplication"""
    try:
        args_key = json.dumps(call.args or {}, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        args_key = str(call.args or {})
    return call.tool_name, args_key


def _dedupe_tool_calls(calls: list[tools.ToolCall]) -> list[tools.ToolCall]:
    """Remove duplicate tool calls while preserving their first occurrence"""
    seen = set()
    deduped: list[tools.ToolCall] = []
    for call in calls:
        key = _tool_call_identity(call)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(call)
    return deduped


def _schedule_system_prompt_count(ctx, session, api_sys, model) -> None:
    """Count system-prompt tokens off the event loop and refresh status"""
    if session is None or not api_sys:
        return

    if ctx is None or getattr(ctx, "background_tasks", None) is None:
        return

    async def _count() -> None:
        try:
            tokens = await asyncio.to_thread(count_tokens, text=api_sys, model=model)
        except Exception:
            logger.debug("system prompt token count failed", exc_info=True)
            return

        try:
            session.system_prompt_tokens = tokens
        except Exception:
            logger.debug("system prompt token store failed", exc_info=True)
            return

        _refresh_agent_status(ctx)

    try:
        task = asyncio.create_task(coro=_count())
    except RuntimeError:
        return

    ctx.background_tasks.add(task)
    task.add_done_callback(ctx.background_tasks.discard)


def _emit_autoprune_statuses(ctx: AgentContext, api_result: dict) -> None:
    """Render one static status line for each context pruning feature that ran"""
    event_handler = getattr(ctx, "event_handler", None)

    if not getattr(event_handler, "is_terminal_presenter", False):
        return

    for feature, stats in (api_result.get("autoprune") or {}).items():
        dispatch_event(
            event_handler,
            StatusChanged(
                message=tr(
                    key=f"autoprune.applied_{feature}",
                    blocks=int(stats["blocks"]),
                    saved=int(stats["saved_chars"]),
                ),
                level="success",
                indent=0,
            ),
        )


async def _stream_send(
    text,
    model,
    ctx,
    session=None,
    images=None,
    message_num=1,
    tool_results=None,
    extras=None,
    background_notifications: list[BackgroundTaskNotification] | None = None,
    persist_text=None,
):
    """Отправляет сообщение со стримингом через API.

    tool_results/extras — структурная доставка результатов раунда в native
    режиме (см. apis.agent_adapter.api_send_message). В text-режиме не
    используются: туда вызывающий код кладёт готовый payload в text.

    Returns: (sanitized_response, inline results, inline call identities, usage)
    """
    from agent.turn import mark_model_request

    mark_model_request()
    stream = LiveStream(model=model, ctx=ctx, message_num=message_num)
    stream.start()
    # Round tracking: каждый запрос к модели — отдельный round.
    _turn_stats = getattr(ctx, "_turn_stats", None)
    _round_start_time = time.monotonic()
    if _turn_stats is not None:
        start_round(_turn_stats)
    usage: dict = {}
    native_tool_calls: list[dict] = []
    reasoning_content: str = ""
    finish_reason = None
    stream_incomplete = False
    try:
        from apis.agent_adapter import api_send_message
        from apis.tool_schemas import get_tool_schemas

        api_proof = await _gather_proof(ctx.working_dir)
        api_sys = build_system_prompt(
            proof=api_proof,
            mode=ctx.mode,
            working_dir=ctx.working_dir,
            memory_query=ctx.memory_query,
        )
        # Системный промт в историю не пишется. Его размер досчитается в фоне
        # после ответа, до этого полоса контекста показывает 0 системных токенов
        api_tools = get_tool_schemas(ctx.mode)
        # Track API request start
        info(
            "api.request.start",
            provider=getattr(session, "provider_id", "unknown")
            if session
            else "unknown",
            model=model,
            tools=len(api_tools) if api_tools else 0,
        )
        working = getattr(ctx, "working_round", None)
        on_retry_attempt = working.set_retry_status if working is not None else None
        api_result = await api_send_message(
            text,
            system_prompt=api_sys,
            on_chunk=stream.on_text_update,
            on_reasoning_chunk=stream.on_reasoning_update,
            on_tool_chunk=stream.on_native_tool_update,
            on_retry_attempt=on_retry_attempt,
            tools=api_tools,
            images=images,
            tool_results=tool_results,
            extras=extras,
            background_notifications=background_notifications,
            persist_text=persist_text,
        )
        working = getattr(ctx, "working_round", None)
        if working is not None:
            working.clear_retry_status()
        _schedule_system_prompt_count(ctx=ctx, session=session, api_sys=api_sys, model=model)
        if isinstance(api_result, dict):
            response = api_result["text"]
            usage = api_result.get("usage") or {}
            native_tool_calls = api_result.get("tool_calls") or []
            reasoning_content = api_result.get("reasoning_content") or ""
            finish_reason = api_result.get("finish_reason")
            stream_incomplete = bool(api_result.get("stream_incomplete", False))
            _emit_autoprune_statuses(ctx=ctx, api_result=api_result)

            # Track API metrics
            if usage:
                input_tok = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
                output_tok = (
                    usage.get("output_tokens") or usage.get("completion_tokens") or 0
                )
                if hasattr(stream, "_ttfb") and stream._ttfb is not None:
                    ttfb = stream._ttfb
                else:
                    ttfb = 0.0
                api_duration = time.monotonic() - stream.start_time

                # Find turn_stats from context
                if _turn_stats is not None:
                    _turn_stats.add_api_call(api_duration, ttfb, input_tok, output_tok)

                info(
                    "api.request.end",
                    duration=api_duration,
                    ttfb=ttfb,
                    input_tokens=input_tok,
                    output_tokens=output_tok,
                    tool_calls=len(native_tool_calls),
                    finish_reason=finish_reason,
                )
        else:
            response = api_result
            reasoning_content = ""
    except asyncio.CancelledError:
        stream.cancel_pending_executions()
        stream.stop(cancelled=True)
        partial = _clean_for_save(stream.buffer).strip() or "[Interrupted]"
        dispatch_event(
            ctx.event_handler,
            ModelResponseReceived(
                partial,
                usage or None,
                reasoning=reasoning_content,
                cancelled=True,
            ),
        )
        if session:
            session.add_assistant_message(
                partial,
                model=model or "",
                usage=usage or None,
                reasoning=reasoning_content,
            )
        from agent.working import finish_working_round

        finish_working_round(ctx)
        raise
    except StreamEarlyAbort:
        logger.info("stream aborted early (precheck failed)")
        stream.cancel_pending_executions()
        stream.stop(show_final=True)
        response = stream.buffer
    except Exception as e:
        error(
            "api.request.error",
            exception=str(e),
            duration=time.monotonic() - stream.start_time,
        )
        stream.cancel_pending_executions()
        stream.stop(cancelled=True)
        from agent.working import finish_working_round

        finish_working_round(ctx)
        raise
    else:
        # A few OpenAI-compatible SSE implementations expose the final text
        # fragment only on the completed response object.  Reconcile it before
        # finalizing the block streamer; otherwise history contains the full
        # answer while the UI intermittently misses its last token.
        if isinstance(response, str):
            await stream.on_text_complete(response)

        # Дожидаемся спекулятивных исполнений до обработки результатов
        await stream.drain_pending_executions()

        stream.stop(show_final=True)
    from agent.turn import mark_response_processing

    mark_response_processing()
    dispatch_event(
        ctx.event_handler,
        ModelResponseReceived(
            _clean_for_save(response if isinstance(response, str) else stream.buffer),
            usage or None,
            reasoning=reasoning_content,
        ),
    )
    working = getattr(ctx, "working_round", None)
    if working is not None:
        # Usage относится ко всему текущему AI response, а не к отдельным
        # native tool calls, которые могли исполниться ещё во время SSE-стрима.
        # message_num меняется только при реальном следующем запросе к модели,
        # поэтому WorkingRound может безопасно дедуплицировать accounting по нему.
        working.set_usage(usage, stream_index=message_num)
        call_names = [
            str(call.get("name") or "")
            for call in native_tool_calls
            if isinstance(call, dict)
        ]
        working.observe_calls(call_names)
    _refresh_agent_status(ctx)
    if _turn_stats is not None:
        end_round(_turn_stats, time.monotonic() - _round_start_time)
    return (
        sanitize_response(response),
        stream.inline_results,
        stream.inline_call_keys,
        usage,
        native_tool_calls,
        reasoning_content,
        finish_reason,
        stream_incomplete,
    )


async def _send_via_api(
    text,
    on_chunk,
    images,
    tool_results=None,
    extras=None,
    background_notifications: list[BackgroundTaskNotification] | None = None,
    persist_text=None,
    return_result: bool = False,
    system_prompt="",
):
    """Отправка через API без стрима для retry-веток в run_agent.

    system_prompt передаём ТОЛЬКО на первом вызове хода (headless run_agent):
    адаптер вставит его как SystemMessage. На последующих вызовах пусто —
    SystemMessage уже в истории, адаптер его не продублирует.
    """
    from agent.turn import mark_model_request, mark_response_processing
    from apis.agent_adapter import api_send_message
    from apis.tool_schemas import get_tool_schemas

    ctx = get_current_context()
    if ctx is None:
        mode = "agent"
    else:
        mode = ctx.mode
    api_tools = get_tool_schemas(mode)
    mark_model_request()
    result = await api_send_message(
        text,
        system_prompt=system_prompt,
        on_chunk=on_chunk,
        tools=api_tools,
        images=images,
        tool_results=tool_results,
        extras=extras,
        background_notifications=background_notifications,
        persist_text=persist_text,
    )
    mark_response_processing()
    # Usage здесь не аккумулируется по истории (run_agent — служебная ветка без
    # сессии/биллинга), но уходит опциональным обработчикам: headless строит по
    # нему сводку «✓ Worked» и полный JSON-отчёт.
    if isinstance(result, dict):
        _emit_autoprune_statuses(ctx=ctx, api_result=result)

        try:
            dispatch_event(
                getattr(ctx, "event_handler", None),
                ModelResponseReceived(result.get("text") or "", result.get("usage")),
            )
        except Exception:
            logger.debug("model response event failed", exc_info=True)
    if return_result:
        if isinstance(result, dict):
            return result

        return {"text": result, "tool_calls": []}

    if isinstance(result, dict):
        return result["text"]

    return result


def _run_user_prompt_hooks(user_message: str, ctx: AgentContext) -> str | None:
    """UserPromptSubmit hooks.

    Возвращает:
      None  — отправка заблокирована hook'ом (continue=false / decision=block);
      ""    — продолжать без доп. контекста;
      str   — доп. контекст для подмешивания в сообщение.
    """
    try:
        from config.hooks import has_hooks

        if not has_hooks("UserPromptSubmit"):
            return ""
        from hooks import run_hooks

        payload = {"prompt": user_message}
        payload.update(_hook_api_route())
        outcome = run_hooks(
            "UserPromptSubmit",
            payload,
            working_dir=ctx.working_dir,
        )
        for msg in outcome.system_messages:
            if ctx.event_handler:
                dispatch_event(ctx.event_handler, StatusChanged(f"↪ {msg}", "info"))
        if outcome.blocked or outcome.stop:
            if ctx.event_handler:
                reason = (
                    outcome.block_reason or "Prompt blocked by UserPromptSubmit hook."
                )
                dispatch_event(
                    ctx.event_handler, StatusChanged(f"⚠︎ {reason}", "warning")
                )
            return None
        return outcome.context_text
    except Exception as e:
        logger.opt(exception=True).warning("UserPromptSubmit hook error ignored: {}", e)
        return ""


def _hook_api_route() -> dict[str, str]:
    """Return active provider and model identifiers for hook payloads"""
    try:
        ctx = get_current_context()
        session = None

        if ctx is not None:
            session = getattr(ctx, "api_session", None)
        if session is not None:
            return {
                "provider": str(session.provider_id),
                "model": str(session.model_id),
            }
    except Exception:
        logger.debug("hook API route lookup failed", exc_info=True)
    return {}


def _fire_stop_hooks(
    final_text: str,
    ctx: AgentContext,
    *,
    stop_hook_count: int = 0,
) -> tuple[bool, str]:
    """Run Stop hooks and return ``(completion_blocked, continuation_prompt)``."""
    try:
        from config.hooks import has_hooks

        if not has_hooks("Stop"):
            return False, ""
        from hooks import run_hooks

        payload = {
            "final_response": final_text,
            "stop_hook_active": stop_hook_count > 0,
            "stop_hook_count": stop_hook_count,
        }
        payload.update(_hook_api_route())
        outcome = run_hooks(
            "Stop",
            payload,
            working_dir=ctx.working_dir,
        )
        for msg in outcome.system_messages:
            if ctx.event_handler:
                dispatch_event(ctx.event_handler, StatusChanged(f"↪ {msg}", "info"))
        if outcome.blocked and not outcome.stop:
            prompt = build_stop_hook_continuation(
                block_reason=outcome.block_reason,
                context_text=outcome.context_text,
            )
            return True, prompt
    except Exception as e:
        logger.opt(exception=True).warning("Stop hook error ignored: {}", e)
    return False, ""


async def _run_agent_impl(
    user_message,
    model=None,
    on_chunk=None,
    working_dir=None,
    history=None,
    images=None,
    event_handler=None,
):
    """Run the headless agent response loop"""
    ctx = get_current_context() or AgentContext(working_dir=working_dir or os.getcwd())
    ctx.working_dir = working_dir or ctx.working_dir
    ctx.event_handler = event_handler or ctx.event_handler
    ctx.memory_query = user_message or ""
    set_current_context(ctx)
    logger.info(
        "run_agent start: model={} workdir={} msg_len={}",
        model,
        ctx.working_dir,
        len(user_message or ""),
    )

    tools.set_working_dir(ctx.working_dir)

    # UserPromptSubmit hooks: могут заблокировать отправку или подмешать контекст.
    extra_context = _run_user_prompt_hooks(user_message, ctx)
    if extra_context is None:
        return ""  # заблокировано hook'ом
    if extra_context:
        user_message = f"{user_message}\n\n[hook context]\n{extra_context}"

    loaded_plan = load_plan_file(ctx.effective_plan_dir)
    if loaded_plan and not loaded_plan.is_complete:
        ctx.plan = loaded_plan
        if ctx.event_handler:
            dispatch_event(ctx.event_handler, PlanUpdated(ctx.plan))

    first_msg = await build_first_message(
        user_message,
        ctx.working_dir,
        history=history,
        plan=ctx.plan,
    )

    # build_first_message больше НЕ вшивает системный промпт в тело сообщения —
    # передаём его отдельно как system_prompt, адаптер вставит SystemMessage.
    api_sys = build_system_prompt(
        proof=await _gather_proof(ctx.working_dir),
        mode=ctx.mode,
        working_dir=ctx.working_dir,
        memory_query=ctx.memory_query,
    )
    api_result = await _send_via_api(
        first_msg,
        on_chunk,
        images,
        return_result=True,
        system_prompt=api_sys,
    )
    full_response = sanitize_response(api_result["text"])
    native_tool_calls = api_result.get("tool_calls") or []
    previous_executed: list[tuple[ToolCall, bool]] | None = None
    stop_hook_count = 0
    while True:
        if _is_api_proxy_error(full_response):
            if ctx.event_handler:
                dispatch_event(
                    ctx.event_handler,
                    StatusChanged(
                        "⚠︎ API returned an error — auto-continuing…", "warning"
                    ),
                )
            api_result = await _send_via_api(
                "continue", on_chunk, None, return_result=True
            )
            full_response = sanitize_response(api_result["text"])
            native_tool_calls = api_result.get("tool_calls") or []
            continue

        calls = _dedupe_tool_calls(native_tool_calls_to_calls(native_tool_calls))
        if calls:
            stop_hook_count = 0
        repeat_tool_notice = build_repeat_tool_notice(previous_executed, calls)
        if not calls:
            if _is_likely_truncated(full_response):
                api_result = await _send_via_api(
                    TOKEN_LIMIT_CONTINUATION, on_chunk, None, return_result=True
                )
                full_response = sanitize_response(api_result["text"])
                native_tool_calls = api_result.get("tool_calls") or []
                continue

            final_text = _clean_for_save(full_response).strip()
            blocked, continuation = _fire_stop_hooks(
                final_text,
                ctx,
                stop_hook_count=stop_hook_count,
            )
            if blocked and stop_hook_count < _MAX_STOP_HOOK_CONTINUES:
                stop_hook_count += 1
                if ctx.event_handler:
                    dispatch_event(
                        ctx.event_handler,
                        StatusChanged(
                            "↪ Stop hook blocked completion — continuing…", "warning"
                        ),
                    )
                api_result = await _send_via_api(
                    continuation,
                    on_chunk,
                    None,
                    return_result=True,
                )
                full_response = sanitize_response(api_result["text"])
                native_tool_calls = api_result.get("tool_calls") or []
                continue
            if blocked and ctx.event_handler:
                dispatch_event(
                    ctx.event_handler,
                    StatusChanged(
                        "↪ Stop hook continuation limit reached; ending the round.",
                        "warning",
                    ),
                )
            return final_text

        # Сохраняем исходный индекс каждого call, чтобы пересобрать results
        # в порядке появления в ответе модели (web_search/subagent исполняются
        # отдельными путями, но их результаты должны вернуться на свои места).
        ws_calls = [
            (i, c)
            for i, c in enumerate(calls)
            if c.tool_name in ("web_search", "web_fetch")
        ]
        subagent_calls = [
            (i, c) for i, c in enumerate(calls) if c.tool_name == "subagent"
        ]
        plain_calls = [
            (i, c)
            for i, c in enumerate(calls)
            if c.tool_name not in ("web_search", "web_fetch", "subagent")
        ]

        from agent.turn import mark_tool_execution

        mark_tool_execution()
        indexed_results: list[tuple[int, tools.ToolResult]] = []
        for idx, sa_call in subagent_calls:
            indexed_results.append(
                (
                    idx,
                    await _execute_subagent_call(sa_call, model, ctx, background=False),
                )
            )

        if ws_calls:
            ws_results = await execute_and_show_async(
                [c for _, c in ws_calls], event_handler=ctx.event_handler
            )
            for (idx, _), r in zip(ws_calls, ws_results, strict=False):
                indexed_results.append((idx, r))

        if plain_calls:
            plain_results = await execute_and_show_async(
                [c for _, c in plain_calls], event_handler=ctx.event_handler
            )
            for (idx, _), r in zip(plain_calls, plain_results, strict=False):
                indexed_results.append((idx, r))

        results = [r for _, r in sorted(indexed_results, key=lambda x: x[0])]
        previous_executed = [
            (call, result.status == "ok")
            for call, result in zip(calls, results, strict=False)
        ]
        result_images = _collect_image_paths(results)
        bg_notice, background_notifications = _partition_background_results(
            results=drain_finished_results()
        )
        struct_results = _build_structured_tool_results(results)
        extras = _build_result_extras(
            plan=ctx.plan,
            working_dir=ctx.working_dir,
            step_tracker=ctx.step_tracker,
            ctx=ctx,
        )
        if bg_notice:
            if extras:
                extras = f"{extras}\n\n{bg_notice}"
            else:
                extras = bg_notice

        if repeat_tool_notice:
            extras = (
                (extras + "\n\n" + repeat_tool_notice)
                if extras
                else repeat_tool_notice
            )
        api_result = await _send_via_api(
            "",
            on_chunk,
            result_images or None,
            tool_results=struct_results,
            extras=extras or None,
            background_notifications=background_notifications,
            return_result=True,
        )
        full_response = api_result["text"]
        native_tool_calls = api_result.get("tool_calls") or []
        ctx.step_tracker.reset()
        full_response = sanitize_response(full_response)


async def run_agent(
    user_message,
    model=None,
    on_chunk=None,
    working_dir=None,
    history=None,
    images=None,
    event_handler=None,
):
    """Run the headless agent loop with cancellation handling"""
    try:
        return await _run_agent_impl(
            user_message,
            model=model,
            on_chunk=on_chunk,
            working_dir=working_dir,
            history=history,
            images=images,
            event_handler=event_handler,
        )
    except asyncio.CancelledError:
        try:
            from apis.agent_adapter import close_pending_native_tool_calls

            close_pending_native_tool_calls()
        except Exception:
            logger.debug(
                "close pending native calls after headless cancellation failed",
                exc_info=True,
            )
        return "[Interrupted]"


async def _execute_subagent_call(
    call: tools.ToolCall,
    model: str,
    ctx: AgentContext,
    *,
    background: bool = True,
) -> tools.ToolResult:
    """Запускает subagent в фоне и сразу возвращает управление главному агенту."""
    from agent.subagents import SubagentOrchestrator, SubagentTask, format_subagent_results
    from tools.subagent_specs import build_subagent_task_specs
    from ui.agent.subagent_view import SubagentBuffer, SubagentTracker

    args, validation_error = validate_and_normalize(
        tool_name="subagent",
        args=call.args,
    )

    if validation_error is not None:
        return tools.ToolResult(
            name="subagent",
            status="error",
            output=validation_error,
            exit_code=1,
            command=call.command,
        )

    call.args = args
    task_specs, summary = build_subagent_task_specs(args)
    tasks = [
        SubagentTask(
            prompt=spec["prompt"],
            role=spec["role"],
            model=spec.get("model"),
            preset=spec.get("preset"),
            depends_on=list(spec.get("depends_on") or []),
            phase=spec.get("phase"),
            label=spec.get("label"),
            model_route=spec.get("model_route"),
        )
        for spec in task_specs
    ]

    if not tasks:
        return tools.ToolResult(
            name="subagent",
            status="error",
            output=(
                "No valid subagent tasks provided. Use prompt, tasks[], or phases[]."
            ),
            exit_code=1,
            command=call.command,
        )

    # Резолвим модель каждого таска заранее — нужно для отображения в шапке.
    from agent.subagent_api import resolve_subagent_task_model

    api_sess_for_label = getattr(ctx, "api_session", None)
    if api_sess_for_label:
        default_pid = api_sess_for_label.provider_id
        default_mid = api_sess_for_label.model_id
    else:
        default_pid = ""
        default_mid = model or config.TARGET_MODEL
    task_models: list[str] = []
    for t_ in tasks:
        try:
            preset_model = None

            if t_.preset:
                preset = PresetRepository().load(name=t_.preset)

                if preset is not None:
                    preset_model = preset.model

            _pid, mid = resolve_subagent_task_model(
                requested_model=t_.model,
                preset_model=preset_model,
                role=t_.role,
                model_route=t_.model_route,
                default_provider_id=default_pid,
                default_model_id=default_mid,
            )
        except Exception:
            mid = default_mid
        task_models.append(mid or "")

    buffers = [
        SubagentBuffer(
            index=i,
            prompt=t.prompt,
            model_label=task_models[i],
            preset=t.preset or "",
            depends_on=t.depends_on,
            phase=t.phase or "",
            label=t.label or "",
            role=t.role or "",
        )
        for i, t in enumerate(tasks)
    ]
    working = getattr(ctx, "working_round", None)
    session = getattr(working, "session", None)

    def account_subagent_usage(input_tokens: int, output_tokens: int) -> None:
        """Add one subagent response to turn and session token totals"""
        current = getattr(ctx, "working_round", None)

        if current is not None and current.active:
            current.add_subagent_usage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

        if session is not None:
            session.add_subagent_usage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

        if ctx.refresh_status is not None:
            ctx.refresh_status()

    for buffer in buffers:
        buffer.bind_usage(account_subagent_usage)

    raw_args = call.args or {}
    tracker = SubagentTracker(
        buffers,
        name=str(raw_args.get("name") or raw_args.get("goal") or ""),
        phased=isinstance(raw_args.get("phases"), list),
    )

    orchestrator = SubagentOrchestrator(
        model=model or config.TARGET_MODEL,
        working_dir=ctx.working_dir,
        buffers=buffers,
        isolate=bool((call.args or {}).get("isolate", False)),
        api_session=getattr(ctx, "api_session", None),
    )

    tracker.start()

    # У неинтерактивного run_agent нет постоянного event loop: fire-and-forget
    # задача была бы отменена при возврате API-вызова. Там сохраняем синхронную
    # семантику; фон нужен постоянному CLI, где есть ввод и насос уведомлений.
    if not background:
        results = []
        try:
            results = await orchestrator.run(tasks)
        except Exception as e:
            logger.warning("subagent orchestrator.run failed: {}", e, exc_info=True)
            return tools.ToolResult(
                name="subagent",
                status="error",
                output=f"Subagent orchestrator failed: {type(e).__name__}: {e}",
                exit_code=1,
                command=call.command,
            )
        finally:
            for result in results:
                if 0 <= result.task_index < len(buffers):
                    buffers[result.task_index].files_changed = len(result.files_changed)
            tracker.stop()
        output = f"Subagent run {summary}\n\n" + format_subagent_results(
            results, run_dir=orchestrator.run_dir
        )
        has_errors = any(result.error for result in results)

        if has_errors:
            status = "error"
            exit_code = 1
        else:
            status = "ok"
            exit_code = 0

        return tools.ToolResult(
            name="subagent",
            status=status,
            output=output,
            exit_code=exit_code,
            command=call.command,
        )

    async def _finish_in_background() -> None:
        """Publish the result of a scheduled subagent run"""
        from tools.runtime.background import finish_external_work, publish_external_result

        results = []
        finished: tools.ToolResult | None = None
        cancelled = False
        try:
            results = await orchestrator.run(tasks)
            for result in results:
                if 0 <= result.task_index < len(buffers):
                    buffers[result.task_index].files_changed = len(result.files_changed)
            output = (
                f"[background subagents finished] Subagent run {summary}\n\n"
                + format_subagent_results(results, run_dir=orchestrator.run_dir)
            )
            has_errors = any(result.error for result in results)

            if has_errors:
                status = "error"
                exit_code = 1
            else:
                status = "ok"
                exit_code = 0

            finished = tools.ToolResult(
                name="subagent",
                status=status,
                output=output,
                exit_code=exit_code,
                command=call.command,
            )
        except asyncio.CancelledError:
            cancelled = True
            for buffer in buffers:
                if buffer.status not in ("done", "error"):
                    buffer.on_error("Cancelled by user.")
            raise
        except Exception as e:
            logger.warning("subagent orchestrator.run failed: {}", e, exc_info=True)
            for buffer in buffers:
                if buffer.status not in ("done", "error"):
                    buffer.on_error(f"{type(e).__name__}: {e}")
            finished = tools.ToolResult(
                name="subagent",
                status="error",
                output=(f"[background subagents failed] {type(e).__name__}: {e}"),
                exit_code=1,
                command=call.command,
            )
        finally:
            try:
                tracker.stop()
            except Exception:
                logger.debug("subagent tracker stop failed", exc_info=True)
            if cancelled:
                finish_external_work()
            elif finished is not None:
                publish_external_result(finished)

    from tools.runtime.background import finish_external_work, register_external_work

    register_external_work()
    try:
        job = asyncio.create_task(
            _finish_in_background(),
            name=f"subagent-run-{id(tracker):x}",
        )
    except Exception:
        finish_external_work()
        tracker.stop()
        raise
    ctx.background_tasks.add(job)
    job.add_done_callback(ctx.background_tasks.discard)

    return tools.ToolResult(
        name="subagent",
        status="ok",
        output=(
            f"Started subagent run {summary} in background. "
            "The delegated scope is now off-limits for your own tool calls until "
            "its results are delivered: do NOT investigate, read, or implement "
            "the same work yourself. End your turn with no further calls and the "
            "run resumes automatically on delivery, or wait with poll. Only "
            "non-overlapping work (report skeleton, unrelated tasks) is allowed"
        ),
        exit_code=0,
        command=call.command,
    )


async def run_agent_interactive(
    user_message,
    model=None,
    working_dir=None,
    is_continuation=False,
    session=None,
    history=None,
    images=None,
    mode="agent",
    background_resume=False,
    background_notifications: list[BackgroundTaskNotification] | None = None,
    event_handler=None,
):
    """Run one interactive agent turn with telemetry"""
    # Start turn tracking
    session_id = ""

    if session:
        session_id = session.id

    turn_stats = start_turn(session_id=session_id)

    logger.info(
        "run_agent_interactive start: model={} mode={} continuation={} msg_len={}",
        model,
        mode,
        is_continuation,
        len(user_message or ""),
    )
    try:
        return await _run_agent_interactive_impl(
            user_message,
            model=model,
            working_dir=working_dir,
            is_continuation=is_continuation,
            session=session,
            history=history,
            images=images,
            mode=mode,
            background_resume=background_resume,
            background_notifications=background_notifications,
            event_handler=event_handler,
            turn_stats=turn_stats,
        )
    finally:
        end_turn(turn_stats)


async def _run_agent_interactive_impl(
    user_message,
    model=None,
    working_dir=None,
    is_continuation=False,
    session=None,
    history=None,
    images=None,
    mode="agent",
    background_resume=False,
    background_notifications: list[BackgroundTaskNotification] | None = None,
    event_handler=None,
    turn_stats: TurnStats | None = None,
):
    """Run the interactive agent response loop"""
    if not is_continuation:
        existing = get_current_context()
        if (
            existing
            and existing.event_handler
            and not getattr(existing.event_handler, "is_terminal_presenter", False)
        ):
            ctx = existing
            ctx.working_dir = working_dir or os.getcwd()
            ctx.mode = mode
        elif existing is not None:
            # Переиспользуем существующий ctx — сохраняем render_store между сообщениями.
            ctx = existing
            ctx.working_dir = working_dir or os.getcwd()
            ctx.mode = mode
        else:
            ctx = AgentContext(working_dir=working_dir or os.getcwd(), mode=mode)
        if event_handler is not None:
            ctx.event_handler = event_handler
        set_current_context(ctx)
    else:
        ctx = get_current_context() or AgentContext(
            working_dir=working_dir or os.getcwd(), mode=mode
        )
        ctx.mode = mode
        if event_handler is not None:
            ctx.event_handler = event_handler
        set_current_context(ctx)

    ctx._turn_stats = turn_stats
    ctx.memory_query = user_message or ""
    ctx.waiting_for_background = False

    tools.set_working_dir(ctx.working_dir)

    if session is not None:
        try:
            session.ensure_dir()
            ctx.plan_dir = str(session.dir)
            ctx.session_id = session.id
        except Exception as e:
            logger.warning("plan_dir from session.dir failed: {}", e)
    ctx.reset_interrupt()
    if not background_resume:
        extra_context = _run_user_prompt_hooks(user_message, ctx)
        if extra_context is None:
            return ""
        if extra_context:
            user_message = f"{user_message}\n\n[hook context]\n{extra_context}"
    # Автодоставка фонового результата — продолжение прежнего пользовательского
    # хода. Working не начинает заново.
    if not is_continuation and ctx.plan is None:
        loaded_plan = load_plan_file(ctx.effective_plan_dir)
        if loaded_plan and not loaded_plan.is_complete:
            ctx.plan = loaded_plan
            if ctx.event_handler:
                dispatch_event(ctx.event_handler, PlanUpdated(ctx.plan))

    if is_continuation:
        parts = []
        if history:
            parts.append(format_conversation_context(history=history))
        parts.append(user_message)
        msg = "\n".join(parts)
    else:
        session_dir = None

        if session:
            session_dir = str(session.dir)

        msg = await build_first_message(
            user_text=user_message,
            working_dir=ctx.working_dir,
            history=history,
            plan=ctx.plan,
            session_dir=session_dir,
        )

    # Не пишем runtime/system/history context в persisted necli Session.
    # API-история живёт в apis.agent_adapter.ApiSession и получает system_prompt
    # отдельно на каждом запросе. Если сохранять эти блоки как session.system,
    # они потом восстанавливаются как часть диалога, дублируют/двигают историю и
    # ухудшают prompt-cache prefix matching.

    first_images = images
    msg_num = 1
    last_usage: dict = {}

    previous_executed: list[tuple[ToolCall, bool]] | None = None
    auto_continue_count = 0
    stop_hook_count = 0
    max_auto_continues = 3
    # Один живой Working-блок на весь ход пользователя. Последующие запросы к
    # модели после инструментов лишь продолжают его через LiveStream.start().
    from agent.working import begin_working_round, continue_working_round

    if background_resume:
        from agent.turn import mark_background_wait

        mark_background_wait()
        continue_working_round(ctx, model or "", msg_num, session=session)
    else:
        begin_working_round(ctx, model or "", msg_num, session=session)
    try:
        (
            full_response,
            inline_results,
            inline_call_keys,
            last_usage,
            native_tool_calls,
            reasoning_content,
            finish_reason,
            stream_incomplete,
        ) = await _stream_send(
            msg,
            model,
            ctx,
            session,
            images=first_images,
            message_num=msg_num,
            background_notifications=background_notifications,
        )
    except asyncio.CancelledError:
        ctx.tool_cancel_scope = None
        # Прервали до первого ответа: full_response/last_usage могли не присвоиться.
        return _handle_hard_interrupt(session, "", model, {})


    while True:
        if _is_api_proxy_error(full_response):
            if ctx.event_handler:
                dispatch_event(
                    ctx.event_handler,
                    StatusChanged(
                        "⚠︎ API returned an error — auto-continuing…", "warning"
                    ),
                )
            if session:
                session.add_assistant_message(
                    full_response,
                    model=model or "",
                    usage=last_usage,
                    reasoning=reasoning_content,
                )

            msg_num += 1
            try:
                (
                    full_response,
                    inline_results,
                    inline_call_keys,
                    last_usage,
                    native_tool_calls,
                    reasoning_content,
                    finish_reason,
                    stream_incomplete,
                ) = await _stream_send(
                    "continue",
                    model,
                    ctx,
                    session,
                    message_num=msg_num,
                )
            except asyncio.CancelledError:
                return _handle_hard_interrupt(session, full_response, model, last_usage)

            continue

        if ctx.interrupted:
            # Native tool calls могут появиться только в финальном ответе API.
            # Рисуем их перед финализацией Stopped, но не передаём executor'у.
            from ui.agent.tool_view import show_command

            for call in native_tool_calls_to_calls(native_tool_calls):
                log_tool_call(call.tool_name, call.args, "skipped (interrupted)")
                show_command(
                    call.command,
                    tool_name=call.tool_name,
                    args=call.args,
                    subtitle="skipped (interrupted)",
                    skipped=True,
                )
            from apis.agent_adapter import close_pending_native_tool_calls

            close_pending_native_tool_calls()
            final = _clean_for_save(full_response).strip() or "[Interrupted]"
            if session:
                session.add_assistant_message(
                    _with_interrupt_marker(final),
                    model=model or "",
                    usage=last_usage,
                    reasoning=reasoning_content,
                )
            from agent.working import finish_working_round

            finish_working_round(ctx, force=True)
            return final

        all_calls = _dedupe_tool_calls(native_tool_calls_to_calls(native_tool_calls))
        if all_calls:
            # A real tool round is forward progress; a later incomplete/no-final
            # response gets a fresh bounded continuation budget.
            auto_continue_count = 0
            stop_hook_count = 0
        repeat_tool_notice = build_repeat_tool_notice(previous_executed, all_calls)
        executed_counts = Counter(inline_call_keys)
        remaining_calls = []
        for c in all_calls:
            # Дедуп по (command, tool_name): два ЛЕГИТИМНО идентичных вызова
            # в одном ответе схлопнутся в один. На практике повтор одинаковой
            # команды в одном раунде — почти всегда дубль парсера, поэтому
            # схлопывание желательно; менять не стоит.
            key = _tool_call_identity(c)
            if executed_counts.get(key, 0) > 0:
                executed_counts[key] -= 1
                continue
            remaining_calls.append(c)

        allowed = []
        blocked_results = []
        for c in remaining_calls:
            if is_tool_allowed(c.tool_name, ctx.mode, c.args):
                allowed.append(c)
            else:
                blocked = build_blocked_result(c, ctx.mode)
                log_tool_call(c.tool_name, c.args, blocked.output)
                blocked_results.append(blocked)
        remaining_calls = allowed

        if blocked_results:
            inline_results.extend(blocked_results)

        subagent_calls = [c for c in remaining_calls if c.tool_name == "subagent"]
        remaining_calls = [c for c in remaining_calls if c.tool_name != "subagent"]

        if subagent_calls or remaining_calls:
            from agent.turn import mark_tool_execution

            mark_tool_execution()

        executed_pairs: list = []
        if subagent_calls:
            for sa_call in subagent_calls:
                working = getattr(ctx, "working_round", None)
                if working is not None:
                    working.begin_call("subagent")
                try:
                    sa_result = await _execute_subagent_call(sa_call, model, ctx)
                finally:
                    if working is not None:
                        working.finish_call("subagent")
                log_tool_call(sa_call.tool_name, sa_call.args, sa_result.output)
                inline_results.append(sa_result)
                executed_pairs.append((sa_call, sa_result))
                _refresh_agent_status(ctx)

        if remaining_calls:
            results = await execute_and_show_async(
                remaining_calls, event_handler=ctx.event_handler
            )
            inline_results.extend(results)
            executed_pairs.extend(zip(remaining_calls, results, strict=False))
            fatal = next((r for r in results if r.fatal), None)
            if fatal:
                if session:
                    session.add_assistant_message(
                        full_response,
                        model=model or "",
                        usage=last_usage,
                        reasoning=reasoning_content,
                    )
                    # Сохраняем native вызовы и ВСЕ собранные результаты
                    # (не только fatal), чтобы replay/resume не теряли раунд.
                    session.add_tool_call_message(
                        _native_calls_json(native_tool_calls), model=model or ""
                    )
                    structured_results = _build_structured_tool_results(inline_results)
                    session.add_tool_result(
                        _native_results_payload(structured_results),
                        model=model or "",
                        tool_results=structured_results,
                    )
                from agent.working import finish_working_round

                finish_working_round(ctx)
                return fatal.output

        previous_executed = [
            (call, result.status == "ok") for call, result in executed_pairs
        ]

        if not inline_results and not all_calls:
            hit_output_limit = str(finish_reason or "").lower() in {
                "length",
                "max_tokens",
                "max_output_tokens",
            }
            needs_auto_continue = (
                stream_incomplete
                or hit_output_limit
                or _is_raw_reasoning_only_response(full_response, reasoning_content)
            )
            if needs_auto_continue and auto_continue_count < max_auto_continues:
                if ctx.event_handler and stream_incomplete:
                    dispatch_event(
                        ctx.event_handler,
                        StatusChanged(
                            "⚠︎ Stream ended unexpectedly, requesting continuation…",
                            "warning",
                        ),
                    )
                if session:
                    session.add_assistant_message(
                        _clean_for_save(full_response).strip(),
                        model=model or "",
                        usage=last_usage,
                        reasoning=reasoning_content,
                    )
                    session.add_system_message(INCOMPLETE_RESPONSE_CONTINUATION, model=model or "")
                auto_continue_count += 1
                msg_num += 1
                try:
                    (
                        full_response,
                        inline_results,
                        inline_call_keys,
                        last_usage,
                        native_tool_calls,
                        reasoning_content,
                        finish_reason,
                        stream_incomplete,
                    ) = await _stream_send(
                        INCOMPLETE_RESPONSE_CONTINUATION,
                        model,
                        ctx,
                        session,
                        message_num=msg_num,
                    )
                except asyncio.CancelledError:
                    return _handle_hard_interrupt(
                        session, full_response, model, last_usage
                    )
                continue

            if _is_likely_truncated(full_response):
                if ctx.event_handler:
                    dispatch_event(
                        ctx.event_handler,
                        StatusChanged(
                            "⚠︎ Response truncated, requesting continuation…", "warning"
                        ),
                    )

                cont = TOKEN_LIMIT_CONTINUATION
                if session:
                    session.add_assistant_message(
                        full_response,
                        model=model or "",
                        usage=last_usage,
                        reasoning=reasoning_content,
                    )
                    session.add_system_message(cont, model=model or "")

                msg_num += 1
                try:
                    (
                        full_response,
                        inline_results,
                        inline_call_keys,
                        last_usage,
                        native_tool_calls,
                        reasoning_content,
                        finish_reason,
                        stream_incomplete,
                    ) = await _stream_send(
                        cont,
                        model,
                        ctx,
                        session,
                        message_num=msg_num,
                    )
                except asyncio.CancelledError:
                    return _handle_hard_interrupt(
                        session, full_response, model, last_usage
                    )

                continue

            # Перед завершением хода доставляем уведомления о завершившихся
            # фоновых задачах — модель продолжит, увидев их вывод.
            bg_notice, background_notifications = _partition_background_results(
                results=drain_finished_results()
            )

            if bg_notice or background_notifications:
                if session:
                    session.add_assistant_message(
                        _clean_for_save(full_response).strip(),
                        model=model or "",
                        usage=last_usage,
                        reasoning=reasoning_content,
                    )
                ctx.step_tracker.reset()
                msg_num += 1
                try:
                    (
                        full_response,
                        inline_results,
                        inline_call_keys,
                        last_usage,
                        native_tool_calls,
                        reasoning_content,
                        finish_reason,
                        stream_incomplete,
                    ) = await _stream_send(
                        "",
                        model,
                        ctx,
                        session,
                        message_num=msg_num,
                        tool_results=[],
                        extras=bg_notice or None,
                        background_notifications=background_notifications,
                    )
                except asyncio.CancelledError:
                    return _handle_hard_interrupt(
                        session, full_response, model, last_usage
                    )
                continue

            final_text = _clean_for_save(full_response).strip()
            blocked, continuation = _fire_stop_hooks(
                final_text,
                ctx,
                stop_hook_count=stop_hook_count,
            )
            if blocked and stop_hook_count < _MAX_STOP_HOOK_CONTINUES:
                stop_hook_count += 1
                if ctx.event_handler:
                    dispatch_event(
                        ctx.event_handler,
                        StatusChanged(
                            "↪ Stop hook blocked completion — continuing…", "warning"
                        ),
                    )
                if session:
                    session.add_assistant_message(
                        final_text,
                        model=model or "",
                        usage=last_usage,
                        reasoning=reasoning_content,
                    )
                    session.add_system_message(continuation, model=model or "")
                msg_num += 1
                try:
                    (
                        full_response,
                        inline_results,
                        inline_call_keys,
                        last_usage,
                        native_tool_calls,
                        reasoning_content,
                        finish_reason,
                        stream_incomplete,
                    ) = await _stream_send(
                        continuation,
                        model,
                        ctx,
                        session,
                        message_num=msg_num,
                    )
                except asyncio.CancelledError:
                    return _handle_hard_interrupt(
                        session, full_response, model, last_usage
                    )
                continue
            if blocked and ctx.event_handler:
                dispatch_event(
                    ctx.event_handler,
                    StatusChanged(
                        "↪ Stop hook continuation limit reached; ending the round.",
                        "warning",
                    ),
                )

            from agent.working import finish_working_round

            finish_working_round(ctx)
            if session:
                session.add_assistant_message(
                    final_text,
                    model=model or "",
                    usage=last_usage,
                    reasoning=reasoning_content,
                )
            return final_text

        saved_msg = None
        if session:
            saved_msg = session.add_assistant_message(
                full_response,
                model=model or "",
                usage=last_usage,
                reasoning=reasoning_content,
            )
        _refresh_agent_status(ctx)

        # Web: фиксируем накопленный текст итерации как assistant-message ДО
        # старта следующего стрима. Иначе фронт-овский liveStream.text будет
        # перезаписан стримом следующей итерации, и промежуточный ответ
        # модели (например "✓ Готов: …" перед получением tool_result) пропадёт.
        try:
            eh = ctx.event_handler
            if eh is not None and hasattr(eh, "emit_stream_chunk"):
                visible = _clean_for_save(full_response).strip()
                if visible:
                    msg_id = None

                    if saved_msg is not None:
                        msg_id = saved_msg.id
                    dispatch_event(
                        eh,
                        StreamChunkReceived(
                            visible, "tool_prefix", message_id=msg_id
                        ),
                    )
        except Exception:
            logger.exception("emit iteration tail tool_prefix failed")

        result_images = _collect_image_paths(inline_results)
        # Native: каждый результат — отдельный ToolMessage (по tool_call_id),
        # extras (план/проверки/статистика) — отдельным HumanMessage. Их
        # формирует apis.agent_adapter.api_send_message из tool_results/
        # extras. Плоский текстовый payload в native НЕ строим и в историю
        # necli как tool_result НЕ пишем — источник истины это структурные
        # ToolMessage в ApiSession (add_tool_result сломал бы парность
        # tool_call/tool_result для провайдера).
        struct_results = _build_structured_tool_results(inline_results)
        # Session tool results keep provider text and structured replay metadata
        # in the same message while live provider delivery uses ToolMessage objects
        if session:
            session.add_tool_call_message(
                _native_calls_json(native_tool_calls), model=model or ""
            )
            session.add_tool_result(
                _native_results_payload(struct_results),
                model=model or "",
                tool_results=struct_results,
            )
        extras = _build_result_extras(
            plan=ctx.plan,
            working_dir=ctx.working_dir,
            step_tracker=ctx.step_tracker,
            ctx=ctx,
        )
        bg_notice, background_notifications = _partition_background_results(
            results=drain_finished_results()
        )

        if bg_notice:
            if extras:
                extras = f"{extras}\n\n{bg_notice}"
            else:
                extras = bg_notice

        if repeat_tool_notice:
            extras = (
                (extras + "\n\n" + repeat_tool_notice)
                if extras
                else repeat_tool_notice
            )
        ctx.step_tracker.reset()
        msg_num += 1
        try:
            (
                full_response,
                inline_results,
                inline_call_keys,
                last_usage,
                native_tool_calls,
                reasoning_content,
                finish_reason,
                stream_incomplete,
            ) = await _stream_send(
                "",
                model,
                ctx,
                session,
                images=result_images or None,
                message_num=msg_num,
                tool_results=struct_results,
                extras=extras or None,
                background_notifications=background_notifications,
            )
        except asyncio.CancelledError:
            return _handle_hard_interrupt(session, full_response, model, last_usage)
