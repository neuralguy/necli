"""Provide shared interactive-run interruption, model resolution, and welcome rendering helpers

Objects:
    _termios: Holds the optional platform terminal-control module when available
    _saved_termios: Stores the terminal state captured before the interactive shell starts
    _console: Provides Rich rendering for command-layer startup output
    _interrupt_controller: Coordinates Ctrl+C escalation for the single active turn

Classes:
    InterruptController: Tracks and escalates interruption state for the active agent task
        __init__: Initializes interruption state for the process controller
        begin: Attaches the controller to a newly started agent task
        end: Detaches a completed task and restores redirected stderr
        active: Returns whether the attached task is still running
        silence_stderr: Redirects stderr while hard cancellation unwinds
        restore_stderr: Restores stderr after hard cancellation handling
        _invalidate_ui: Requests an immediate shell redraw after interruption state changes
        escalate: Advances soft interruption, hard cancellation, or emergency process exit

Functions:
    _save_termios: Captures terminal attributes for emergency restoration
    _restore_termios: Restores captured terminal attributes or applies a sane terminal fallback
    _notice: Emits one command-layer notice through the shell output path
    interrupt_controller: Returns the process interruption controller used by UI and Telegram paths
    _write_now: Writes emergency output directly to the real terminal stream
    _run_with_interrupt: Runs one agent task with Ctrl+C escalation and session persistence
    _resolve_or_exit: Resolves a model name or terminates after showing available models
    _format_relative_time: Formats a session timestamp as compact relative time
    _build_left_content: Builds model, workspace, integration, and session welcome metadata
    _build_right_content: Builds welcome tips and recent-session information
    _print_welcome: Renders the startup welcome panel and stores replay parameters
    _print_response_separator: Ensures one blank static row after a completed response
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Awaitable
from typing import Any

try:
    import termios as _termios
except ImportError:
    _termios = None

from rich.align import Align
from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

import apis.model_catalog as app_models
import config
from agent.context import AgentContext, get_current_context
from config.i18n import t as tr
from config.logger import logger
from config.themes import ansi_24bit
from config.themes import t as theme_color
from session import storage
from session.session import Session
from ui.formatting import format_tokens
from ui.shell import ensure_static_blank, get_shell, print_static
from ui.terminal_title import set_session_terminal_title

_saved_termios: list[Any] | None = None
_console = Console()


def _save_termios() -> None:
    """Capture terminal attributes for emergency restoration"""
    global _saved_termios

    if _termios is None:
        return

    try:
        _saved_termios = _termios.tcgetattr(sys.stdin.fileno())
    except (OSError, ValueError) as exc:
        _saved_termios = None
        logger.debug(f"terminal state capture failed: {exc}")


def _restore_termios() -> None:
    """Restore captured terminal attributes or apply a sane terminal fallback"""
    global _saved_termios

    if _termios is None:
        return

    descriptor = sys.stdin.fileno()
    terminal_state = _saved_termios
    _saved_termios = None

    if terminal_state is not None:
        try:
            _termios.tcsetattr(descriptor, _termios.TCSADRAIN, terminal_state)
            return
        except (OSError, ValueError) as exc:
            logger.debug(f"terminal state restore failed: {exc}")

    try:
        subprocess.run(
            ["stty", "sane"],
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug(f"terminal sane fallback failed: {exc}")


def _notice(markup: str) -> None:
    """Emit one command-layer notice through the shell output path"""
    print_static(renderable=markup)


class InterruptController:
    """Track and escalate interruption state for the active agent task"""

    def __init__(self) -> None:
        """Initialize interruption state for the process controller"""
        self.level = 0
        self.task: asyncio.Task[Any] | None = None
        self.ctx: AgentContext | None = None
        self.hard_at: float | None = None
        self._saved_stderr = None

    def begin(
        self,
        task: asyncio.Task[Any],
        context: AgentContext | None = None,
    ) -> None:
        """Attach the controller to a newly started agent task"""
        self.task = task

        if context is None:
            context = get_current_context()

        self.ctx = context
        self.level = 0
        self.hard_at = None

    def end(self, task: asyncio.Task[Any]) -> None:
        """Detach a completed task and restore redirected stderr"""

        if self.task is task:
            self.task = None
            self.ctx = None

        self.restore_stderr()

    @property
    def active(self) -> bool:
        """Return whether the attached task is still running"""

        if self.task is None:
            return False

        return not self.task.done()

    def silence_stderr(self) -> None:
        """Redirect stderr while hard cancellation unwinds"""

        if self._saved_stderr is not None:
            return

        try:
            redirected = open(os.devnull, "w")
        except OSError as exc:
            logger.debug(f"stderr redirect failed: {exc}")
            return

        self._saved_stderr = sys.stderr
        sys.stderr = redirected

    def restore_stderr(self) -> None:
        """Restore stderr after hard cancellation handling"""
        saved = self._saved_stderr

        if saved is None:
            return

        self._saved_stderr = None

        if sys.stderr is not saved:
            try:
                sys.stderr.close()
            except OSError as exc:
                logger.debug(f"redirected stderr close failed: {exc}")

        sys.stderr = saved

    @staticmethod
    def _invalidate_ui() -> None:
        """Request an immediate shell redraw after interruption state changes"""
        shell = get_shell()

        if shell is not None:
            shell.invalidate()

    def escalate(self) -> int:
        """Advance soft interruption, hard cancellation, or emergency process exit"""

        if not self.active:
            return 0

        context = self.ctx

        if context is None:
            context = get_current_context()

        self.level += 1

        if self.level == 1:
            if context is not None:
                context.interrupted = True
                context.interrupt_level = 1

            self._invalidate_ui()
            return 1

        if self.level >= 3:
            _restore_termios()
            _write_now(
                text=(
                    f"\r\033[K  \033[{ansi_24bit(color=theme_color(role='error'))}m■■■\033[0m "
                    "\033[2mForce exit\033[0m\n"
                )
            )
            os._exit(130)

        if context is not None:
            context.hard_interrupted = True
            context.interrupt_level = 2
            cancel_scope = getattr(context, "tool_cancel_scope", None)

            if cancel_scope is not None:
                cancel_scope.cancel()

        self._invalidate_ui()
        self.hard_at = time.monotonic()
        self.silence_stderr()

        if self.task is not None and not self.task.done():
            self.task.cancel()

        return 2


_interrupt_controller = InterruptController()


def interrupt_controller() -> InterruptController:
    """Return the process interruption controller used by UI and Telegram paths"""
    return _interrupt_controller


def _write_now(text: str) -> None:
    """Write emergency output directly to the real terminal stream"""

    try:
        sys.__stdout__.write(text)
        sys.__stdout__.flush()
    except OSError as exc:
        logger.debug(f"emergency terminal write failed: {exc}")


async def _run_with_interrupt(
    coroutine: Awaitable[Any],
    session: Session,
    agent_context: AgentContext | None = None,
) -> tuple[float, bool]:
    """Run one agent task with Ctrl+C escalation and session persistence"""
    started = time.monotonic()
    task = asyncio.ensure_future(coroutine)
    controller = interrupt_controller()
    controller.begin(task=task, context=agent_context)

    async def cancel_watchdog() -> None:
        """Force process exit when hard cancellation cannot stop the active task"""
        timeout = 3.0

        while True:
            await asyncio.sleep(0.2)

            if task.done():
                return

            hard_at = controller.hard_at

            if (
                controller.level >= 2
                and hard_at is not None
                and time.monotonic() - hard_at > timeout
            ):
                _restore_termios()
                controller.restore_stderr()
                _write_now(
                    text=(
                        f"\r\033[K  \033[{ansi_24bit(color=theme_color(role='error'))}m■■\033[0m "
                        "\033[2mTask did not cancel in time — force exit\033[0m\n"
                    )
                )
                os._exit(130)

    watchdog = asyncio.create_task(cancel_watchdog())
    cancelled = False

    try:
        try:
            await task
        except asyncio.CancelledError:
            if controller.level == 0:
                raise
        except Exception:
            if controller.level == 0:
                raise
        finally:
            watchdog.cancel()

            try:
                await watchdog
            except asyncio.CancelledError:
                pass

            controller.end(task=task)

        cancelled = controller.level > 0
        duration = time.monotonic() - started
        await asyncio.to_thread(storage.save, session=session)
        return duration, cancelled
    except (BrokenPipeError, ConnectionError, OSError):
        controller.end(task=task)

        if not cancelled:
            _notice(
                markup=(
                    f"\n  [{theme_color(role='error')}]✗ API connection error"
                    f"[/{theme_color(role='error')}]"
                )
            )

        await asyncio.to_thread(storage.save, session=session)
        raise
    except Exception as exc:
        controller.end(task=task)
        logger.opt(exception=True).error(f"agent run failed: {type(exc).__name__}: {exc}")

        if not cancelled:
            _notice(
                markup=(
                    f"\n  [{theme_color(role='error')}]✗ {escape(str(exc))}"
                    f"[/{theme_color(role='error')}]"
                )
            )

        await asyncio.to_thread(storage.save, session=session)
        raise


def _resolve_or_exit(name: str) -> str:
    """Resolve a model name or terminate after showing available models"""
    resolved = app_models.resolve_model(name=name)

    if resolved is not None:
        return resolved

    _console.print(
        f"[{theme_color(role='error')}]Model not found: {escape(name)}"
        f"[/{theme_color(role='error')}]"
    )

    for model in app_models.list_models():
        _console.print(f"  • {model}")

    raise SystemExit(1)


def _format_relative_time(timestamp: float) -> str:
    """Format a session timestamp as compact relative time"""

    if not timestamp:
        return ""

    delta = time.time() - timestamp

    if delta < 60:
        return "just now"

    if delta < 3_600:
        return f"{int(delta // 60)}m ago"

    if delta < 86_400:
        return f"{int(delta // 3_600)}h ago"

    if delta < 1_209_600:
        return f"{int(delta // 86_400)}d ago"

    if delta < 5_184_000:
        return f"{int(delta // 604_800)}w ago"

    return f"{int(delta // 2_592_000)}mo ago"


def _build_left_content(
    model: str,
    session: Session,
    display_workdir: str,
    n_lsp: int = 0,
    n_mcp: int = 0,
    mcp_tools: int = 0,
    telegram_info: str = "",
) -> Group:
    """Build model, workspace, integration, and session welcome metadata"""
    heading = Text()
    heading.append("✦  ", style=f"bold {theme_color(role='accent')}")
    heading.append(tr(key="welcome.tagline"), style=f"bold {theme_color(role='success')}")
    heading.append("\n")
    heading.append(model, style=f"bold {theme_color(role='accent')}")
    api_id = config.get_active_api()

    if api_id:
        heading.append(f"  ·  {api_id}", style="dim")

    metadata = Text("\n\n")
    metadata.append("cwd  ", style="dim")
    metadata.append(display_workdir, style=f"bold {theme_color(role='success')}")

    if n_lsp > 0:
        metadata.append("\n")
        metadata.append("lsp  ", style="dim")
        metadata.append(
            tr(key="welcome.lsp_ready", n=n_lsp),
            style=f"bold {theme_color(role='success')}",
        )
        metadata.append(" (lazy)", style="dim")

    if n_mcp > 0:
        metadata.append("\n")
        metadata.append("mcp  ", style="dim")
        metadata.append(
            tr(key="welcome.mcp_ready", n=n_mcp, tools=mcp_tools),
            style=f"bold {theme_color(role='success')}",
        )

    if telegram_info:
        metadata.append("\n")
        metadata.append("tg   ", style="dim")
        metadata.append(telegram_info, style=f"bold {theme_color(role='success')}")

    if session.message_count > 0:
        metadata.append("\n")
        metadata.append("sess ", style="dim")
        metadata.append(session.id[:16], style="bold")
        metadata.append(
            f"  ·  {session.message_count} msg  ·  "
            f"↑{format_tokens(session.raw_input_tokens)} "
            f"↓{format_tokens(session.output_tokens)}",
            style="dim",
        )

    return Group(Align.center(heading), metadata)


def _build_right_content() -> Group:
    """Build welcome tips and recent-session information"""
    tips = Text()
    tips.append(tr(key="welcome.tips_title") + "\n", style=f"bold {theme_color(role='accent')}")
    tips.append(tr(key="welcome.tip_type") + " ")
    tips.append("/help", style=f"bold {theme_color(role='accent')}")
    tips.append(" " + tr(key="welcome.tip_help") + "\n", style="dim")
    tips.append(tr(key="welcome.tip_use") + " ")
    tips.append("@file", style=f"bold {theme_color(role='accent')}")
    tips.append(" " + tr(key="welcome.tip_at") + "\n", style="dim")
    tips.append(tr(key="welcome.tip_press") + " ")
    tips.append("Tab", style=f"bold {theme_color(role='accent')}")
    tips.append(" " + tr(key="welcome.tip_tab") + "\n", style="dim")
    tips.append(tr(key="welcome.tip_press") + " ")
    tips.append("Ctrl+C", style=f"bold {theme_color(role='accent')}")
    tips.append(" " + tr(key="welcome.tip_ctrl_c"), style="dim")
    recent = Text()
    recent.append(
        "\n\n" + tr(key="welcome.recent") + "\n", style=f"bold {theme_color(role='accent')}"
    )

    try:
        sessions = storage.list_sessions(limit=4, fast=True)
    except (OSError, ValueError) as exc:
        logger.debug(f"recent session listing failed: {exc}")
        sessions = []

    if sessions:
        for session_data in sessions:
            timestamp = session_data.get("updated_at") or session_data.get("created_at") or 0
            relative = _format_relative_time(timestamp=timestamp)
            title = (session_data.get("title") or session_data.get("id", ""))[:38]
            recent.append(f"{relative:>7}  ", style="dim")
            recent.append(f"{title}\n")

        recent.append("/sessions", style=f"bold {theme_color(role='accent')}")
        recent.append(" " + tr(key="welcome.for_more"), style="dim")
    else:
        recent.append(tr(key="welcome.no_sessions_yet"), style="dim")

    return Group(tips, recent)


def _print_welcome(
    model: str,
    session: Session,
    workdir: str = ".",
    n_lsp: int = 0,
    n_mcp: int = 0,
    mcp_tools: int = 0,
    tg_info: str = "",
) -> None:
    """Render the startup welcome panel"""
    set_session_terminal_title(session=session)
    home = os.path.expanduser("~")
    absolute_workdir = os.path.abspath(workdir)
    display_workdir = absolute_workdir

    if absolute_workdir == home:
        display_workdir = "~"
    elif absolute_workdir.startswith(f"{home}{os.sep}"):
        display_workdir = f"~{absolute_workdir[len(home) :]}"

    left = _build_left_content(
        model=model,
        session=session,
        display_workdir=display_workdir,
        n_lsp=n_lsp,
        n_mcp=n_mcp,
        mcp_tools=mcp_tools,
        telegram_info=tg_info,
    )
    right = _build_right_content()
    _console.print()

    if _console.size.width >= 118:
        divider = Text("\n".join(["│"] * 10), style=f"dim {theme_color(role='accent')}")
        table = Table.grid(padding=(0, 2), expand=False, pad_edge=False)
        table.add_column(width=50, no_wrap=False)
        table.add_column(width=1, no_wrap=True)
        table.add_column(width=50, no_wrap=False)
        table.add_row(left, divider, right)
        body = table
    else:
        body = Group(left, Text(""), right)

    _console.print(
        Panel(
            body,
            title=f"[bold {theme_color(role='accent')}]✦[/bold {theme_color(role='accent')}]",
            title_align="left",
            border_style=theme_color(role="accent"),
            padding=(1, 2),
            expand=False,
        )
    )
    _console.print()


def _print_response_separator() -> None:
    """Ensure one blank static row after a completed response"""
    ensure_static_blank()
