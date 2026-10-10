import asyncio
from dataclasses import replace
from pathlib import Path

from necli.application.agent.context import AgentContext
from necli.application.agent.messages import _truncate, gather_proof
from necli.application.agent.sanitizer import strip_reasoning_tags
from necli.application.agent.working import finish_working_round
from necli.application.planning.service import strip_plan_progress
from necli.application.prompts.context import (
    build_stop_hook_continuation,
    format_background_results,
)
from necli.application.tools.tool_calls import tool_call_identity
from necli.core.models.agent_events import AgentNotice, StatusChanged, StatusRefreshRequested
from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.hooks import HookPort


async def stop_background_subagent_tasks(ctx: AgentContext) -> None:
    """Cancel and join subagent tasks owned by one agent context"""
    tasks = list(ctx.background_tasks)
    ctx.background_tasks.clear()

    for task in tasks:
        task.cancel()

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def clean_for_save(text: str) -> str:
    """Remove reasoning and plan progress before session persistence"""
    return strip_plan_progress(text=strip_reasoning_tags(text=text))


def handle_hard_interrupt(session, full_response, model, last_usage, *, ctx: AgentContext) -> str:
    """Save partial output and finalize a hard-interrupted working round"""

    ctx.tool_cancel_scope = None

    try:
        if session is not None:
            partial = clean_for_save(text=full_response or "").strip()
            session.add_assistant_message(
                content=f"{partial}\n\n[Interrupted]", model=model or "", usage=last_usage or {}
            )
    except Exception as error:
        ctx.diagnostics.record(
            level="DEBUG", event_name="session.partial.error", message=str(error), values={}
        )

    if ctx.conversation is not None:
        ctx.conversation.close_pending_calls(reason="hard interrupt")

    try:
        finish_working_round(ctx=ctx, force=True)
    except Exception as error:
        ctx.diagnostics.record(
            level="DEBUG", event_name="turn.finish.error", message=str(error), values={}
        )

    ctx.event_handler.emit(event=AgentNotice(code="agent.interrupted", parameters={}))
    return "[Interrupted]"


def refresh_agent_status(ctx: AgentContext | None) -> None:
    """Request a refresh of externally presented agent status"""
    if ctx is None:
        return

    ctx.event_handler.emit(event=StatusRefreshRequested())


def partition_background_results(
    results: list[ToolResult | BackgroundTaskNotification], *, context: AgentContext
) -> tuple[str, list[BackgroundTaskNotification]]:
    """Separate shell task notifications from other background results"""
    notifications = [result for result in results if isinstance(result, BackgroundTaskNotification)]
    outputs = [
        _truncate(text=result.output, result_cache=context.result_cache)
        for result in results
        if isinstance(result, ToolResult) and result.output
    ]

    if outputs:
        notice = format_background_results(outputs=outputs)
    else:
        notice = ""

    return notice, notifications


def collect_image_paths(results: list[ToolResult]) -> list[Path]:
    """Collect existing image paths from tool results"""
    paths = []

    for result in results:
        if result.image_path and result.image_path.exists():
            paths.append(result.image_path)

        for path in result.image_paths or []:
            if path and path.exists():
                paths.append(path)

    return paths


def dedupe_tool_calls(calls: list[ToolCall]) -> list[ToolCall]:
    """Remove duplicate tool calls while preserving their first occurrence"""
    seen = set()
    deduped = []

    for call in calls:
        key = tool_call_identity(call=call)

        if key in seen:
            continue

        seen.add(key)
        deduped.append(call)

    return deduped


def schedule_system_prompt_count(ctx, session, api_sys, model) -> None:
    """Count system-prompt tokens off the event loop and refresh status"""
    if session is None or not api_sys:
        return

    if ctx is None or getattr(ctx, "background_tasks", None) is None:
        return

    async def count() -> None:
        """Count and publish prompt tokens for the current session"""
        try:
            tokens = await asyncio.to_thread(ctx.token_counter.count, text=api_sys, model=model)
        except Exception as error:
            ctx.diagnostics.record(
                level="DEBUG", event_name="tokens.count.error", message=str(error), values={}
            )
            return

        try:
            session.system_prompt_tokens = tokens
        except Exception as error:
            ctx.diagnostics.record(
                level="DEBUG", event_name="tokens.store.error", message=str(error), values={}
            )
            return

        refresh_agent_status(ctx=ctx)

    try:
        task = asyncio.create_task(coro=count())
    except RuntimeError:
        return

    ctx.background_tasks.add(task)
    task.add_done_callback(ctx.background_tasks.discard)


def emit_autoprune_statuses(ctx: AgentContext, api_result: dict) -> None:
    """Emit a notice for each context pruning feature that ran"""
    for feature, stats in (api_result.get("autoprune") or {}).items():
        ctx.event_handler.emit(
            event=AgentNotice(
                code=f"autoprune.applied_{feature}",
                parameters={"blocks": int(stats["blocks"]), "saved": int(stats["saved_chars"])},
                level="success",
                indent=0,
            )
        )


async def prepare_interactive_system_prompt(*, ctx):
    """Build the current system context for one interactive model request"""
    proof = await gather_proof(working_dir=ctx.working_dir)
    mode = AgentMode(value=ctx.mode)
    assembler = ctx.prompt_assembler
    context = replace(
        assembler.assemble(
            proof=proof, mode=mode, working_dir=ctx.working_dir, memory_query=ctx.memory_query
        ),
        model=ctx.conversation.selection,
    )

    return ctx.prompt_builder.build(context=context)


def hook_api_route(*, ctx: AgentContext) -> dict[str, str]:
    """Return active provider and model identifiers for hook payloads"""
    session = ctx.api_session

    if session is not None:
        return {"provider": str(session.provider_id), "model": str(session.model_id)}

    return {}


def run_user_prompt_hooks(user_message: str, ctx: AgentContext, *, hooks: HookPort) -> str | None:
    """Run submission hooks and return context or a blocked result"""
    try:
        payload = {"prompt": user_message}
        payload.update(hook_api_route(ctx=ctx))
        outcome = hooks.run(
            event="UserPromptSubmit", payload=payload, working_directory=Path(ctx.working_dir)
        )

        for message in outcome.get("system_messages", ()):
            ctx.event_handler.emit(event=StatusChanged(message=message, level="info"))

        if outcome.get("blocked") or outcome.get("stop"):
            if ctx.event_handler:
                reason = outcome.get("block_reason")

                if reason:
                    ctx.event_handler.emit(event=StatusChanged(message=reason, level="warning"))
                else:
                    ctx.event_handler.emit(
                        event=AgentNotice(
                            code="hook.prompt_blocked", parameters={}, level="warning"
                        )
                    )

            return None

        return outcome.get("context_text", "")
    except Exception as exception:
        ctx.diagnostics.record(
            level="WARNING", event_name="hook.prompt.error", message=str(exception), values={}
        )
        return ""


def fire_stop_hooks(
    final_text: str, ctx: AgentContext, *, hooks: HookPort, stop_hook_count: int = 0
) -> tuple[bool, str]:
    """Run Stop hooks and return completion blocking and continuation text"""
    try:
        payload = {
            "final_response": final_text,
            "stop_hook_active": stop_hook_count > 0,
            "stop_hook_count": stop_hook_count,
        }
        payload.update(hook_api_route(ctx=ctx))
        outcome = hooks.run(event="Stop", payload=payload, working_directory=Path(ctx.working_dir))

        for message in outcome.get("system_messages", ()):
            ctx.event_handler.emit(event=StatusChanged(message=message, level="info"))

        if outcome.get("blocked") and not outcome.get("stop"):
            return True, build_stop_hook_continuation(
                block_reason=outcome.get("block_reason", ""),
                context_text=outcome.get("context_text", ""),
            )
    except Exception as exception:
        ctx.diagnostics.record(
            level="WARNING", event_name="hook.stop.error", message=str(exception), values={}
        )

    return False, ""
