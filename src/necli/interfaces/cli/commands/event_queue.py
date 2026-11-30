import asyncio

from necli.core.models.telegram import IncomingMessage
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.ui.submissions import SUBMIT_BG_RESUME, SUBMIT_TG

BACKGROUND_COMMAND = '\x00bg-resume'
TELEGRAM_ACTION_PREFIX = '\x00tg-action:'


def _queue_background_resume(state: InteractiveState) -> None:
    """Queue an agent continuation when background work finished during a queued command"""

    pending_finished = state.agent_run.runtime.background.has_pending_finished()

    if (
        state.background_resume_blocked
        or state.agent_run.context.hard_interrupted
        or not state.agent_run.context.waiting_for_background
        or not state.frontend_services.settings.get(key="background_autoresume", default=True)
        or not pending_finished
    ):
        return

    shell = state.shell

    if shell is not None:
        shell.submissions.put_nowait(item=(SUBMIT_BG_RESUME, None))


async def _tg_pump(state: InteractiveState, tg_bridge) -> None:
    """Forward accepted Telegram messages into the shared submission queue"""

    while True:
        queue = None

        if tg_bridge.is_running:
            queue = tg_bridge.incoming_queue

        if queue is None:
            await asyncio.sleep(delay=1.0)
            continue

        try:
            msg = await asyncio.wait_for(fut=queue.get(), timeout=1.0)
        except (TimeoutError, asyncio.TimeoutError):
            continue

        if not isinstance(msg, IncomingMessage):
            continue

        text = msg.text.strip()

        if not text and not msg.documents:
            continue

        if msg.message_id is None and text.startswith("__tg_action__:"):
            queue_obj = getattr(state, "agent_queue", None)

            if queue_obj is not None:
                action = text.split(":", 1)[1]
                queue_obj.submit_slash(text=f"{TELEGRAM_ACTION_PREFIX}{action}", urgent=action == "stop_background")

            continue

        shell = state.shell

        if shell is None:
            continue

        msg.text = text
        shell.submissions.put_nowait(item=(SUBMIT_TG, msg))


async def _bg_pump(state: InteractiveState) -> None:
    """Queue one continuation when completed background work needs attention"""

    background = state.agent_run.runtime.background
    while True:
        shell = state.shell
        event = background.get_finish_event()

        if shell is None or event is None:
            await asyncio.sleep(delay=0.5)
            continue

        await event.wait()

        if (
            state.background_resume_blocked
            or state.agent_run.context.hard_interrupted
            or not state.agent_run.context.waiting_for_background
            or not state.frontend_services.settings.get(key="background_autoresume", default=True)
            or not background.has_pending_finished()
        ):
            background.clear_finish_event(force=True)
            continue

        background.clear_finish_event(force=True)
        shell.submissions.put_nowait(item=(SUBMIT_BG_RESUME, None))
