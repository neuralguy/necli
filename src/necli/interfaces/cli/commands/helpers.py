from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any
from functools import partial
from traceback import format_exception
from necli.core.ports.settings import SettingsPort

try:
    import termios as _termios
except ImportError:
    _termios = None

from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from necli.application.agent.context import AgentContext, get_current_context
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_24bit, ansi_style
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.sessions.session import Session
from necli.interfaces.shared.localization import Localization
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui.formatting import format_tokens
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.terminal_title import set_session_terminal_title

_saved_termios: list[Any] | None = None
_console = Console()


def _diagnose(*, diagnostics: DiagnosticSink, event_name: str, error: Exception, level: str = "debug") -> None:
    """Record a helper failure in the current run, without process-global logging."""
    diagnostics.record(
        level=level, event_name=event_name,
        message=str(error),
        values={"error_type": type(error).__name__, "traceback": "".join(format_exception(error))},
    )


def _save_termios(*, diagnostics: DiagnosticSink) -> None:
    """Capture terminal attributes for emergency restoration"""
    global _saved_termios

    if _termios is None or not sys.stdin.isatty():
        return

    try:
        _saved_termios = _termios.tcgetattr(sys.stdin.fileno())
    except (OSError, ValueError) as exc:
        _saved_termios = None
        _diagnose(diagnostics=diagnostics, event_name="terminal.termios_capture_failed", error=exc)


def _restore_termios(*, diagnostics: DiagnosticSink) -> None:
    """Restore captured terminal attributes or apply a sane terminal fallback"""
    global _saved_termios

    if _termios is None or not sys.stdin.isatty():
        return

    descriptor = sys.stdin.fileno()
    terminal_state = _saved_termios
    _saved_termios = None

    if terminal_state is not None:
        try:
            _termios.tcsetattr(descriptor, _termios.TCSADRAIN, terminal_state)
            return
        except (OSError, ValueError) as exc:
            _diagnose(diagnostics=diagnostics, event_name="terminal.termios_restore_failed", error=exc)

    try:
        subprocess.run(
            ["stty", "sane"],
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _diagnose(diagnostics=diagnostics, event_name="terminal.termios_sane_failed", error=exc)


def _notice(markup: str, *, shell: Shell | None) -> None:
    """Emit an interruption notice through the current run or fallback console."""
    if shell is not None:
        shell.print_static(renderable=markup)
    else:
        _console.print(markup)


class InterruptController:
    """Track and escalate interruption state for the active agent task"""

    def __init__(self) -> None:
        """Initialize interruption state for one interactive session"""
        self.level = 0
        self.task: asyncio.Task[Any] | None = None
        self.ctx: AgentContext | None = None
        self.hard_at: float | None = None
        self._saved_stderr = None
        self._invalidate_callback: Callable[[], None] | None = None
        self._colors: Callable[..., str] | None = None
        self._diagnostics: DiagnosticSink | None = None

    def begin(
        self,
        task: asyncio.Task[Any],
        context: AgentContext | None = None,
        invalidate: Callable[[], None] | None = None,
        colors: Callable[..., str] | None = None,
        diagnostics: DiagnosticSink | None = None,
    ) -> None:
        """Attach the controller to a newly started agent task"""
        self.task = task

        if context is None:
            context = get_current_context()

        self.ctx = context
        self._invalidate_callback = invalidate
        self._colors = colors
        self._diagnostics = diagnostics
        self.level = 0
        self.hard_at = None

    def end(self, task: asyncio.Task[Any]) -> None:
        """Detach a completed task and restore redirected stderr"""

        if self.task is task:
            self.task = None
            self.ctx = None
            self._invalidate_callback = None
            self._colors = None

        self.restore_stderr()
        if self.task is None:
            self._diagnostics = None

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
            if self._diagnostics is not None:
                _diagnose(diagnostics=self._diagnostics, event_name="terminal.stderr_redirect_failed", error=exc)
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
                if self._diagnostics is not None:
                    _diagnose(diagnostics=self._diagnostics, event_name="terminal.stderr_close_failed", error=exc)

        sys.stderr = saved

    def _invalidate_ui(self) -> None:
        """Invalidate only the UI associated with the active interruptible task."""
        if self._invalidate_callback is not None:
            self._invalidate_callback()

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
            if self._diagnostics is not None:
                _restore_termios(diagnostics=self._diagnostics)
            _write_now(
                text=(
                    f"\r\033[K  \033[{ansi_24bit(color=(self._colors or theme_color)(role='error'))}m{current_ui_settings().get(key='symbols.stopped') * 3}\033[0m "
                    f"{ansi_style(name='secondary')}Force exit\033[0m\n"
                ), diagnostics=self._diagnostics,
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


def _write_now(text: str, *, diagnostics: DiagnosticSink | None) -> None:
    """Write emergency output directly to the real terminal stream"""

    try:
        sys.__stdout__.write(text)
        sys.__stdout__.flush()
    except OSError as exc:
        if diagnostics is not None:
            _diagnose(diagnostics=diagnostics, event_name="terminal.emergency_write_failed", error=exc)


async def _run_with_interrupt(
    coroutine: Awaitable[Any],
    session: Session,
    agent_context: AgentContext | None = None,
    *, session_service: FrontendSessionService, shell: Shell | None, colors: Callable[..., str], controller: InterruptController, diagnostics: DiagnosticSink,
) -> tuple[float, bool]:
    """Run one agent task with Ctrl+C escalation and session persistence"""
    started = time.monotonic()
    task = asyncio.ensure_future(coroutine)
    controller.begin(task=task, context=agent_context, invalidate=shell.invalidate if shell is not None else None, colors=colors, diagnostics=diagnostics)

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
                _restore_termios(diagnostics=diagnostics)
                controller.restore_stderr()
                _write_now(
                    text=(
                        f"\r\033[K  \033[{ansi_24bit(color=colors(role='error'))}m{current_ui_settings().get(key='symbols.stopped') * 2}\033[0m "
                        f"{ansi_style(name='secondary')}Task did not cancel in time — force exit\033[0m\n"
                    ), diagnostics=diagnostics,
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
        await asyncio.to_thread(session_service.save, session=session)
        return duration, cancelled
    except (BrokenPipeError, ConnectionError, OSError):
        controller.end(task=task)

        if not cancelled:
            _notice(
                shell=shell, markup=(
                    f"\n  [{colors(role='error')}]{current_ui_settings().get(key='symbols.error')} API connection error"
                    f"[/{colors(role='error')}]"
                )
            )

        await asyncio.to_thread(session_service.save, session=session)
        raise
    except Exception as exc:
        controller.end(task=task)
        _diagnose(diagnostics=diagnostics, event_name="terminal.agent_run_failed", error=exc, level="error")

        if not cancelled:
            _notice(
                shell=shell, markup=(
                    f"\n  [{colors(role='error')}]{current_ui_settings().get(key='symbols.error')} {escape(str(exc))}"
                    f"[/{colors(role='error')}]"
                )
            )

        await asyncio.to_thread(session_service.save, session=session)
        raise


def _resolve_or_exit(
    name: str, *, settings: SettingsPort,
    resolve_model: Callable[[str], str | None],
    list_models: Callable[[], list[str]],
) -> str:
    """Resolve a model name or terminate after showing available models"""
    colors = partial(theme_color, settings=settings)
    resolved = resolve_model(name)

    if resolved is not None:
        return resolved

    _console.print(
        f"[{colors(role='error')}]Model not found: {escape(name)}"
        f"[/{colors(role='error')}]"
    )

    for model in list_models():
        _console.print(f"  {settings.get(key='symbols.bullet')} {model}")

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
    *, localize: Callable[..., str], active_api: str, colors: Callable[..., str],
) -> Group:
    """Build model, workspace, integration, and session welcome metadata"""
    heading = Text()
    heading.append(current_ui_settings().get(key="symbols.welcome") + "  ", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    heading.append(localize(key="welcome.tagline"), style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='success')}")
    heading.append("\n")
    heading.append(model, style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    api_id = active_api

    if api_id:
        heading.append(f"{current_ui_settings().get(key='symbols.metric_separator')}{api_id}", style=current_ui_settings().get(key="styles.secondary"))

    metadata = Text("\n\n")
    metadata.append("cwd  ", style=current_ui_settings().get(key="styles.secondary"))
    metadata.append(display_workdir, style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='success')}")

    if n_lsp > 0:
        metadata.append("\n")
        metadata.append("lsp  ", style=current_ui_settings().get(key="styles.secondary"))
        metadata.append(
            localize(key="welcome.lsp_ready", n=n_lsp),
            style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='success')}",
        )
        metadata.append(" (lazy)", style=current_ui_settings().get(key="styles.secondary"))

    if n_mcp > 0:
        metadata.append("\n")
        metadata.append("mcp  ", style=current_ui_settings().get(key="styles.secondary"))
        metadata.append(
            localize(key="welcome.mcp_ready", n=n_mcp, tools=mcp_tools),
            style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='success')}",
        )

    if telegram_info:
        metadata.append("\n")
        metadata.append("tg   ", style=current_ui_settings().get(key="styles.secondary"))
        metadata.append(telegram_info, style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='success')}")

    if session.message_count > 0:
        metadata.append("\n")
        metadata.append("sess ", style=current_ui_settings().get(key="styles.secondary"))
        metadata.append(session.id[:16], style=current_ui_settings().get(key="styles.strong"))
        metadata.append(
            f"{current_ui_settings().get(key='symbols.metric_separator')}{session.message_count} msg" 
            f"{current_ui_settings().get(key='symbols.metric_separator')}"
            f"{current_ui_settings().get(key='symbols.cache_tokens')}{format_tokens(n=session.cache_read_tokens)} "
            f"{current_ui_settings().get(key='symbols.input_tokens')}{format_tokens(n=session.input_tokens - session.cache_read_tokens)} "
            f"{current_ui_settings().get(key='symbols.output_tokens')}{format_tokens(n=session.output_tokens)}",
            style=current_ui_settings().get(key="styles.secondary"),
        )

    return Group(Align.center(heading), metadata)


def _build_right_content(*, sessions: FrontendSessionService, localize: Callable[..., str], colors: Callable[..., str], diagnostics: DiagnosticSink) -> Group:
    """Build welcome tips and recent-session information"""
    tips = Text()
    tips.append(localize(key="welcome.tips_title") + "\n", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    tips.append(localize(key="welcome.tip_type") + " ")
    tips.append("/help", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    tips.append(" " + localize(key="welcome.tip_help") + "\n", style=current_ui_settings().get(key="styles.secondary"))
    tips.append(localize(key="welcome.tip_use") + " ")
    tips.append("@file", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    tips.append(" " + localize(key="welcome.tip_at") + "\n", style=current_ui_settings().get(key="styles.secondary"))
    tips.append(localize(key="welcome.tip_press") + " ")
    tips.append("Tab", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    tips.append(" " + localize(key="welcome.tip_tab") + "\n", style=current_ui_settings().get(key="styles.secondary"))
    tips.append(localize(key="welcome.tip_press") + " ")
    tips.append("Ctrl+C", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
    tips.append(" " + localize(key="welcome.tip_ctrl_c"), style=current_ui_settings().get(key="styles.secondary"))
    recent = Text()
    recent.append(
        "\n\n" + localize(key="welcome.recent") + "\n", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}"
    )

    try:
        sessions = sessions.list_sessions(limit=4, fast=True)
    except (OSError, ValueError) as exc:
        _diagnose(diagnostics=diagnostics, event_name="terminal.recent_sessions_failed", error=exc)
        sessions = []

    if sessions:
        for session_data in sessions:
            timestamp = session_data.get("updated_at") or session_data.get("created_at") or 0
            relative = _format_relative_time(timestamp=timestamp)
            title = (session_data.get("title") or session_data.get("id", ""))[:38]
            recent.append(f"{relative:>7}  ", style=current_ui_settings().get(key="styles.secondary"))
            recent.append(f"{title}\n")

        recent.append("/sessions", style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}")
        recent.append(" " + localize(key="welcome.for_more"), style=current_ui_settings().get(key="styles.secondary"))
    else:
        recent.append(localize(key="welcome.no_sessions_yet"), style=current_ui_settings().get(key="styles.secondary"))

    return Group(tips, recent)


def _build_welcome_panel(
    model: str,
    session: Session,
    workdir: str = ".",
    n_lsp: int = 0,
    n_mcp: int = 0,
    mcp_tools: int = 0,
    tg_info: str = "",
    *, sessions: FrontendSessionService, localize: Callable[..., str], active_api: str, colors: Callable[..., str], diagnostics: DiagnosticSink,
) -> Panel:
    """Build the startup welcome panel without printing it"""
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
        localize=localize,
        active_api=active_api,
        colors=colors,
    )
    right = _build_right_content(sessions=sessions, localize=localize, colors=colors, diagnostics=diagnostics)

    if _console.size.width >= current_ui_settings().get(key="limits.welcome_columns_threshold"):
        divider = Text("\n".join([current_ui_settings().get(key="symbols.vertical")] * current_ui_settings().get(key="limits.welcome_divider_lines")), style=f"{current_ui_settings().get(key='styles.secondary')} {colors(role='accent')}")
        table = Table.grid(padding=tuple(current_ui_settings().get(key="paddings.welcome_grid")), expand=False, pad_edge=False)
        table.add_column(width=current_ui_settings().get(key="limits.welcome_column_width"), no_wrap=False)
        table.add_column(width=1, no_wrap=True)
        table.add_column(width=current_ui_settings().get(key="limits.welcome_column_width"), no_wrap=False)
        table.add_row(left, divider, right)
        body = table
    else:
        body = Group(left, Text(""), right)

    return Panel(
        body,
        box=getattr(box, current_ui_settings().get(key="borders.welcome")),
        title=Text(current_ui_settings().get(key="symbols.welcome"), style=f"{current_ui_settings().get(key='styles.strong')} {colors(role='accent')}"),
        title_align="left",
        border_style=colors(role="accent"),
        padding=tuple(current_ui_settings().get(key="paddings.welcome")),
        expand=False,
    )


def _print_welcome(
    model: str,
    session: Session,
    workdir: str = ".",
    n_lsp: int = 0,
    n_mcp: int = 0,
    mcp_tools: int = 0,
    tg_info: str = "",
    *, sessions: FrontendSessionService, localization: Localization, active_api: str, diagnostics: DiagnosticSink, colors: Callable[..., str],
) -> None:
    """Render the startup welcome panel"""
    set_session_terminal_title(session=session, localization=localization, diagnostics=diagnostics)
    panel = _build_welcome_panel(
        model=model,
        session=session,
        workdir=workdir,
        n_lsp=n_lsp,
        n_mcp=n_mcp,
        mcp_tools=mcp_tools,
        tg_info=tg_info,
        sessions=sessions,
        localize=localization.t,
        active_api=active_api,
        colors=colors,
        diagnostics=diagnostics,
    )
    _console.print()
    _console.print(panel)
    _console.print()


def _print_response_separator(*, shell: Shell) -> None:
    """Ensure one blank static row on the current run-owned shell."""
    shell.ensure_static_blank()
