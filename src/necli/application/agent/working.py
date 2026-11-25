from typing import Any

from necli.application.agent.turn import mark_background_wait
from necli.core.models.agent_events import RoundProgressEvent
from necli.core.models.tools import ToolResult


def begin_working_round(ctx: Any, model: str = "", message_num: int = 1) -> None:
    """Emit the start of progress for one user turn"""
    ctx.event_handler.emit(
        RoundProgressEvent(kind="start", model=model, index=message_num)
    )


def continue_working_round(ctx: Any, model: str = "", message_num: int = 1) -> None:
    """Emit progress for a continued model response"""
    ctx.event_handler.emit(
        RoundProgressEvent(kind="continue", model=model, index=message_num)
    )


def wait_for_background(*, ctx: Any, results: list[ToolResult]) -> bool:
    """Suspend the main turn when a tool schedules work requiring exclusive waiting"""
    if not any(result.status == "ok" and result.data.get("wait_for_background") for result in results):
        return False

    mark_background_wait()
    ctx.waiting_for_background = True
    ctx.event_handler.emit(event=RoundProgressEvent(kind="waiting"))
    return True


def finish_working_round(
    ctx: Any,
    *,
    force: bool = False,
    outcome: str | None = None,
) -> None:
    """Emit completion or background-waiting progress for one user turn"""
    if ctx is None:
        return

    running = False

    if not force:
        manager = ctx.background_manager

        if manager is not None:
            running = manager.running()

    if not force and running:
        ctx.waiting_for_background = True
        ctx.event_handler.emit(event=RoundProgressEvent(kind="waiting", outcome=outcome))
        return

    ctx.waiting_for_background = False
    ctx.event_handler.emit(event=RoundProgressEvent(kind="finish", outcome=outcome))
