from typing import Any

from necli.core.models.agent_events import RoundProgressEvent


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
        ctx.event_handler.emit(RoundProgressEvent(kind="waiting", outcome=outcome))
        return

    ctx.waiting_for_background = False
    ctx.event_handler.emit(RoundProgressEvent(kind="finish", outcome=outcome))
