from __future__ import annotations

import asyncio
import html
import time
from traceback import format_exception
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from necli.application.agent.context import get_current_context
if TYPE_CHECKING:
    from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.commands.git_status import build_status_line
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.shared.localization import Localization
from necli.interfaces.cli.ui.agent.replay import clear_terminal, replay, replay_async
from necli.interfaces.cli.ui.agent.tool_view import is_expanded_preview
from necli.interfaces.cli.ui.terminal_title import set_session_terminal_title
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from rich.console import Console
from rich.spinner import Spinner
from rich.text import Text


def _diagnose(*, state: InteractiveState, level: str, event_name: str, message: str, error: Exception | None = None, **values: object) -> None:
    """Record terminal events against the services of the active run."""
    if error is not None:
        values["error"] = str(error)
        values["error_type"] = type(error).__name__
        values["traceback"] = "".join(format_exception(error))
    state.frontend_services.diagnostics.record(
        level=level, event_name=event_name, message=message, values=values,
    )


@contextmanager
def _busy(*, state: InteractiveState, label: str) -> Iterator[None]:
    """Expose a busy indicator through the active shell or Rich fallback"""
    shell = state.shell
    strong = current_ui_settings().get(key="styles.strong")

    if shell is None:
        with Console().status(
            status=f"[{strong} {t(role='info')}]{label}[/]",
            spinner=current_ui_settings().get(key="spinner.rich_name"),
        ):
            yield

        return

    spinner = Spinner(
        name=current_ui_settings().get(key="spinner.rich_name"),
        text=label,
        style=f"{strong} {t(role='info')}",
    )

    def busy_provider() -> Spinner:
        """Return the live spinner so shell refreshes animate the busy zone"""
        return spinner

    shell.set_dynamic(key="busy", renderable=busy_provider)

    try:
        yield
    finally:
        shell.clear_dynamic(key="busy")


def _log_task_error(task: asyncio.Task, *, state: InteractiveState) -> None:
    """Report a failure from one detached asyncio task"""

    if task.cancelled():
        return

    exc = task.exception()

    if exc is not None:
        _diagnose(state=state, level="warning", event_name="terminal.task_failed", message="Detached terminal task failed", error=exc, task_name=task.get_name())
        if state.shell is not None:
            state.shell.print_block(renderable=Text(f"Task {task.get_name()} failed: {exc}", style=t(role="error", settings=state.frontend_services.settings)))


def _set_activity_status(state: InteractiveState, status: str) -> None:
    """Update activity state in the prompt and terminal title"""

    if state.prompt_input is not None:
        state.prompt_input.set_activity_status(status=status, session=state.session)
        return

    try:
        set_session_terminal_title(
            session=state.session, status=status,
            localization=Localization(settings=state.frontend_services.settings),
            diagnostics=state.agent_run.runtime.diagnostics,
        )
    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.activity_failed", message="Terminal activity status update failed", error=exc)


def _notify_turn_done(elapsed: float | None, *, state: InteractiveState, cancelled: bool = False) -> None:
    """Dispatch a completion notification only when the main agent is finished"""
    notifications = getattr(state, "notifications", None)

    if notifications is None:
        return

    context = state.agent_run.context

    if context.waiting_for_background or context.has_running_subagents():
        return

    shell = state.shell
    focused = shell is not None and getattr(shell, "focused", False)

    try:
        notifications.notify_turn_finished(
            elapsed=elapsed, focused=bool(focused), now=time.monotonic(), cancelled=cancelled,
        )
    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.notification_failed", message="Turn-finish notification failed", error=exc)


def _set_memory_cleanup_indicator(*, state: InteractiveState, active: bool) -> None:
    """Update the dynamic memory-cleanup indicator"""

    shell = getattr(state, "shell", None)

    if shell is None:
        return

    key = "memory-cleanup"

    if not active:
        shell.clear_dynamic(key=key)
        return

    frames = shell.ui.settings.get(key="spinner.frames")

    def _frame() -> Text:
        """Render the current memory-cleanup spinner frame"""

        frame = frames[int(time.monotonic() * 10) % len(frames)]
        return Text(
            f"  {frame} {shell.localization.t(key='memory.cleanup_running')}",
            style=t(role="info"),
        )

    shell.set_dynamic(key=key, renderable=_frame)


def _make_status_refresher(state: InteractiveState) -> Callable[[], None]:
    """Build a thread-safe status refresh callback for agent hooks"""

    def _refresh() -> None:
        """Refresh status on the shell event loop"""

        shell = getattr(state, "shell", None)

        if shell is not None:
            loop = getattr(shell, "_loop", None)
        else:
            loop = None

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if loop is not None and running is not loop:
            try:
                loop.call_soon_threadsafe(_refresh_status, state)
            except RuntimeError as exc:
                _diagnose(state=state, level="error", event_name="terminal.status_schedule_failed", message="Status refresh reschedule failed", error=exc)

            return

        _refresh_status(state=state)

    return _refresh


def _refresh_status(state: InteractiveState) -> None:
    """Refresh shell status, queued messages, and current agent context bindings"""

    shell = getattr(state, "shell", None)

    if shell is not None:
        queue = getattr(state, "agent_queue", None)

        if queue is None:
            extra = ""
        else:
            extra = queue.status_text() or ""

        shell.set_status(build_status_line(state=state, extra=extra))
        queue = getattr(state, "agent_queue", None)

        if queue is not None and queue.current_kind is not None:
            queued = queue.pending_message_texts()
        else:
            queued = []

        shell.set_queued_messages(messages=queued)

    agent_run = getattr(state, "agent_run", None)

    if agent_run is not None:
        state.projection.context = agent_run.context
    else:
        state.projection.context = get_current_context()
    state.projection.session = state.session
    state.projection.refresh_status = _make_status_refresher(state=state)
    state.projection.refresh_activity = lambda *, activity: _set_activity_status(state=state, status=activity)


def _ctrl_o_replay(state: InteractiveState) -> None:
    """Replay the current round with the requested tool-preview expansion state"""

    try:
        queue = getattr(state, "agent_queue", None)

        if queue is not None and queue.busy:
            return

        store = state.projection.render_store

        if store is None or len(store) == 0:
            return

        with use_cli_projection(projection=state.projection):
            next_expanded = not is_expanded_preview()
        _diagnose(state=state, level="debug", event_name="terminal.replay_toggle", message="Tool preview toggled", expanded=next_expanded, item_count=len(store))
        existing = getattr(state, "_history_replay_task", None)
        if existing is not None and not existing.done():
            return

        # The terminal uses an event loop; synchronous replay is retained only
        # for headless callers and tests without an attached live application.
        shell = getattr(state, "shell", None)
        if shell is not None and getattr(shell, "app", None) is not None:
            async def draw_history():
                try:
                    clear_terminal()
                    with use_cli_projection(projection=state.projection):
                        await replay_async(store=store, expand=next_expanded)
                    _refresh_status(state=state)
                except Exception as exc:
                    _diagnose(state=state, level="error", event_name="terminal.replay_failed", message="Tool preview replay failed", error=exc)

            state._history_replay_task = asyncio.create_task(draw_history(), name="ui-history-replay")
        else:
            clear_terminal()
            with use_cli_projection(projection=state.projection):
                replay(store=store, expand=next_expanded)
            _refresh_status(state=state)
    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.replay_failed", message="Tool preview replay failed", error=exc)


def _mirror_user_to_tg(text: str, tg_bridge, *, state: InteractiveState) -> None:
    """Mirror a submitted user message to the Telegram presenter when connected"""

    try:
        if tg_bridge.is_running:
            if len(text) > 1500:
                tail = max(0, 1500 - 750 - 20)
                text = f"{text[:750]}\n…(truncated {len(text) - 1500} chars)…\n{text[-tail:]}"
            tg_bridge.send(text=f"👤 <b>User</b>\n{html.escape(s=text, quote=False)}", bypass_silent=True)
    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.telegram_mirror_failed", message="Mirroring user submission failed", error=exc)


def _turn_paused_for_background(agent_run: object | None, *, cancelled: bool) -> bool:
    """Report whether the finished turn is pausing for still-running background work"""

    if cancelled:
        return False

    if agent_run is not None:
        context = agent_run.context
    else:
        context = get_current_context()

    return context is not None and context.waiting_for_background
