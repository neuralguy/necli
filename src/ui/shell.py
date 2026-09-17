"""Own the process-wide prompt-toolkit application and terminal input frame

Classes:
    _CollapsibleFileHistory - Persists full prompts while loading compact UI representations
        __init__ - Initializes the history file and loaded entry mappings
        load_history_strings - Loads compact prompt representations and their full-text mappings
        store_entry - Stores a full prompt with its compact UI representation
        resolve - Restores a compact prompt to its matching full history entry
    _CollapsibleThreadedHistory - Loads collapsible prompt history without blocking the UI
        append_entry - Appends a full prompt and its compact UI representation
        resolve - Restores a compact prompt to its matching full history entry
    Shell - Owns persistent terminal input, dynamic output, overlays, and row state
        __init__ - Initializes terminal rendering and input state
        instance - Returns the active process-wide shell
        set_instance - Replaces the active process-wide shell
        _build_buffers - Creates input and overlay buffers
        clear_mascot - Cancels the active mascot request and clears its inline response
        start_mascot_request - Replaces the mascot request without blocking input or command dispatch
        mascot_think - Animates a waiting phrase beneath the mascot prompt
        mascot_reveal - Streams a mascot answer beneath its prompt
        _set_mascot_hint - Stores the current mascot input hint
        mascot_say - Selects and displays one mascot phrase event
        _on_input_text_changed - Tracks the most recent prompt activity
        _on_completions_changed - Schedules redraw after asynchronous completion updates
        _restart_completion - Restarts completion after non-insert buffer edits
        _on_overlay_text - Forwards overlay-buffer text changes
        _submit_text - Normalizes and queues one prompt submission
        _trim_history - Removes prompt history older than seven days
        invalidate - Requests an application redraw
        _style - Builds the prompt-toolkit style from the active theme
        _ticker - Drives time-dependent shell updates
        start - Starts the persistent prompt-toolkit application
        print_exit_notice - Replaces the input frame with a final message
        stop - Stops ticker and application tasks

Functions:
    _prune_history_file - Removes prompt history entries older than seven days
    get_shell - Returns the active process-wide shell
    print_static - Prints one renderable into terminal scrollback
    ensure_static_blank - Ensures scrollback currently ends with a blank row
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import time
from collections import deque
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import FileHistory, ThreadedHistory
from prompt_toolkit.input import create_input
from prompt_toolkit.styles import Style
from rich.console import Console

from config.atomic import atomic_write_text
from config.i18n import t as _i18n
from config.logger import logger
from config.paths import BASE_DIR
from config.themes import t
from config.ui import ui as ui_config
from ui.completer import make_combined_completer
from ui.focus import bind_focus_reporting_to_raw_mode, wrap_input_for_focus_tracking
from ui.mascot_talk import Talker
from ui.overlay import Overlay
from ui.rendering import RichBridge
from ui.rows import RowGroup
from ui.shell_keys import ShellKeyBindingMixin
from ui.shell_layout import ShellLayoutMixin
from ui.shell_output import ShellOutputMixin
from ui.submissions import SUBMIT_SLASH, SUBMIT_USER
from ui.terminal import color_system_for, detect_color_depth


def _prune_history_file(path: str | Path, *, now: datetime | None = None) -> bool:
    """Remove prompt history entries older than seven days"""
    history_path = Path(path)

    try:
        lines = history_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return False

    records: list[tuple[str, datetime | None, str | None, list[str]]] = []
    timestamp_text = ""
    timestamp: datetime | None = None
    display_line: str | None = None
    entry_lines: list[str] = []

    def finish_record() -> None:
        """Append the current parsed history record when one is active"""
        if timestamp_text:
            records.append(
                (timestamp_text, timestamp, display_line, entry_lines.copy())
            )

    for line in lines:
        if line.startswith("# "):
            finish_record()
            timestamp_text = line[2:].strip()
            display_line = None
            entry_lines = []

            try:
                timestamp = datetime.fromisoformat(timestamp_text)
            except ValueError:
                logger.debug(f"Invalid history timestamp {timestamp_text!r}")
                timestamp = None
        elif timestamp_text and line.startswith("#ui "):
            display_line = line
        elif timestamp_text and line.startswith("+"):
            entry_lines.append(line[1:])

    finish_record()

    current = now or datetime.now()
    cutoff = current - timedelta(days=7)

    def is_recent(record_time: datetime | None) -> bool:
        """Report whether one parsed history timestamp is inside retention"""
        if record_time is None:
            return True

        comparable_cutoff = cutoff

        if record_time.tzinfo is not None and comparable_cutoff.tzinfo is None:
            comparable_cutoff = comparable_cutoff.astimezone(record_time.tzinfo)
        elif record_time.tzinfo is None and comparable_cutoff.tzinfo is not None:
            record_time = record_time.replace(tzinfo=comparable_cutoff.tzinfo)

        return record_time >= comparable_cutoff

    kept = [record for record in records if is_recent(record_time=record[1])]

    if len(kept) == len(records):
        return False

    output_parts: list[str] = []

    for stamp, _record_time, display, entry in kept:
        output_parts.append(f"\n# {stamp}\n")

        if display is not None:
            output_parts.append(f"{display}\n")

        output_parts.extend(f"+{line}\n" for line in entry)

    atomic_write_text(path=history_path, text="".join(output_parts))
    return True


class _CollapsibleFileHistory(FileHistory):
    """Persist full prompts while loading compact UI representations"""

    def __init__(self, filename: str) -> None:
        """Initialize the history file and compact-to-full mappings"""
        super().__init__(filename=filename)
        self._blocks: dict[str, str] = {}

    def load_history_strings(self):
        """Load compact prompt representations and their full-text mappings"""
        strings: list[str] = []
        lines: list[str] = []
        display: str | None = None
        block_spans: dict[str, list[int]] = {}

        def add() -> None:
            """Append one parsed history entry"""
            nonlocal display, block_spans

            if not lines:
                return

            full = "".join(lines)[:-1]
            shown = display

            if shown is None:
                if len(full) > 5000:
                    marker = _i18n(key="prompt.pasted_chars", n=len(full))
                    shown = f"{marker[:-1]} #{hashlib.sha256(full.encode()).hexdigest()[:16]}]"
                    self._blocks[shown] = full
                else:
                    shown = full

            strings.append(shown)

            for marker, (start, end) in block_spans.items():
                self._blocks[marker] = full[start:end]

            display = None
            block_spans = {}

        history_path = Path(self.filename)

        if history_path.exists():
            with history_path.open(
                mode="r", encoding="utf-8", errors="replace"
            ) as stream:
                for line in stream:
                    if line.startswith("+"):
                        lines.append(line[1:])
                    else:
                        add()
                        lines = []

                        if line.startswith("#ui "):
                            try:
                                loaded = json.loads(line[4:])
                            except json.JSONDecodeError as exc:
                                logger.warning(
                                    f"Invalid prompt history display metadata: {exc}"
                                )
                                loaded = None

                            if isinstance(loaded, dict):
                                display = loaded["display"]
                                block_spans = loaded["blocks"]

                add()

        return reversed(strings)

    def store_entry(self, *, string: str, display: str, blocks: dict[str, str]) -> None:
        """Store a full prompt with its compact UI representation"""
        self._blocks.update(blocks)
        block_spans: dict[str, tuple[int, int]] = {}

        for marker, block in self._blocks.copy().items():
            if marker in display:
                start = string.find(block)

                if start >= 0:
                    block_spans[marker] = (start, start + len(block))

        with Path(self.filename).open(
            mode="a", encoding="utf-8", errors="replace"
        ) as stream:
            stream.write(f"\n# {datetime.now()}\n")

            if display != string:
                metadata = {"display": display, "blocks": block_spans}
                stream.write(f"#ui {json.dumps(metadata, ensure_ascii=False)}\n")

            for line in string.split("\n"):
                stream.write(f"+{line}\n")

    def resolve(self, *, string: str) -> str:
        """Restore compact markers without replacing surrounding edited text"""
        for marker, block in self._blocks.copy().items():
            string = string.replace(marker, block)

        return string


class _CollapsibleThreadedHistory(ThreadedHistory):
    """Load collapsible prompt history without blocking the UI"""

    def append_entry(self, *, string: str, display: str, blocks: dict[str, str]) -> None:
        """Append a full prompt and its compact UI representation"""
        with self._lock:
            self._loaded_strings.insert(0, display)

        self.history.store_entry(string=string, display=display, blocks=blocks)

    def resolve(self, *, string: str) -> str:
        """Restore compact markers without replacing surrounding edited text"""
        return self.history.resolve(string=string)


class Shell(ShellKeyBindingMixin, ShellLayoutMixin, ShellOutputMixin):
    """Own persistent terminal input, dynamic output, overlays, and row state"""

    _instance: Shell | None = None

    def __init__(self, working_dir: str = ".") -> None:
        """Initialize terminal rendering and input state"""
        depth = detect_color_depth()
        self.color_depth = depth
        self.bridge = RichBridge(color_system=color_system_for(depth=depth))
        self.term = Console(
            file=sys.__stdout__,
            force_terminal=True,
            color_system=color_system_for(depth=depth),
            soft_wrap=False,
        )

        self.submissions: asyncio.Queue = asyncio.Queue()
        self.app: Application | None = None
        self._stopped = asyncio.Event()
        self._ticker_task: asyncio.Task | None = None

        self._dynamic: dict[str, Any] = {}
        self._dynamic_order: list[str] = []
        self._dynamic_version: int = 0
        self._status_text: str = ""
        self._notice_text: str = ""
        self._confirm_exit_until: float | None = None
        self._dyn_cache: tuple[Any, str] | None = None
        self._ovl_cache: tuple[Any, str] | None = None
        self._static_queue: deque[Callable[[], None]] = deque()
        self._static_flush_pending: bool = False
        self._static_tail_blank: bool = False
        self._rows: dict[str, RowGroup] = {}
        self._rows_order: list[str] = []
        self._row_focus: int = -1
        self._row_window_start: int = 0
        self._queued_messages: list[str] = []
        self._goal_text: str = ""
        self._goal_status: str = "idle"
        self._goal_row: RowGroup | None = None
        self._recalled_queue_drafts: list[str] = []
        self._recalled_queue_count: int = 0
        self._changing_queue_input: bool = False

        self.overlay: Overlay | None = None
        self._overlay_stack: list[Overlay] = []
        self._mascot_answer: str = ""
        self._mascot_question: str = ""
        self._mascot_complete: bool = False
        self._mascot_task: asyncio.Task[None] | None = None

        self.mode: str = "agent"
        self.on_mode_toggle: Callable[[str], None] | None = None
        self.status_provider: Callable[[], str] | None = None
        self.on_ctrl_o: Callable[[], None] | None = None
        self.on_edit_queued: Callable[[], str | None] | None = None
        self.submission_text_transform: Callable[[str], str] | None = None
        self.submission_history_transform: (
            Callable[[str], tuple[str, dict[str, str]]] | None
        ) = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._mascot_hint = ""
        self._mascot_hint_at = 0.0
        self._mascot_active_at = time.monotonic()
        self._mascot_session_started = time.monotonic()
        self._mascot_session_hour = 0
        self._mascot_sleeping = False

        if ui_config.get("mascot.enabled", True):
            # Mascot idle duration in seconds
            self.mascot_idle_sec = (
                max(1.0, float(ui_config.get("mascot.sleep_after_min", 5))) * 60.0
            )
            first_done = bool(ui_config.get("mascot.first_run_shown", False))
            self.mascot_talk = Talker(first_done=first_done)

            if not first_done:
                ui_config.set("mascot.first_run_shown", True)
                self._set_mascot_hint(
                    text=self.mascot_talk.pick(event="first_run", force=True)
                )
            else:
                hour = datetime.now().hour

                if hour < 6 or hour >= 23:
                    part = "start_night"
                elif hour < 12:
                    part = "start_morning"
                elif hour < 18:
                    part = "start_day"
                else:
                    part = "start_evening"

                self._set_mascot_hint(text=self.mascot_talk.pick(event=part, force=True))

        else:
            self.mascot_talk = None

        self._build_buffers(working_dir=working_dir)
        self._build_keys()
        self._build_layout()

    @classmethod
    def instance(cls) -> Shell | None:
        """Return the active process-wide shell"""
        return cls._instance

    @classmethod
    def set_instance(cls, shell: Shell | None) -> None:
        """Replace the active process-wide shell"""
        cls._instance = shell

    def _build_buffers(self, working_dir: str) -> None:
        """Create input and overlay buffers"""
        self.completer, self.file_completer = make_combined_completer(
            working_dir=working_dir
        )
        history_file = str(BASE_DIR / "history")
        self._history_file = history_file

        try:
            _prune_history_file(path=history_file)
        except OSError:
            logger.debug("history prune failed", exc_info=True)

        self.input_buffer = Buffer(
            name="input",
            completer=self.completer,
            complete_while_typing=True,
            auto_suggest=AutoSuggestFromHistory(),
            history=_CollapsibleThreadedHistory(
                history=_CollapsibleFileHistory(filename=history_file)
            ),
            multiline=True,
            accept_handler=None,
        )
        self.input_buffer.on_completions_changed += self._on_completions_changed
        self.input_buffer.on_text_changed += self._on_input_text_changed
        self.overlay_buffer = Buffer(name="overlay", multiline=False)
        self.overlay_buffer.on_text_changed += self._on_overlay_text

    def clear_mascot(self) -> None:
        """Cancel the active mascot request and clear its inline response"""
        if self._mascot_task is not None:
            self._mascot_task.cancel()
            self._mascot_task = None

        self._mascot_answer = ""
        self._mascot_question = ""
        self._mascot_complete = False
        self._poke_pane.reset()
        self.invalidate()

    def start_mascot_request(
        self, question: str, request: Coroutine[Any, Any, None]
    ) -> None:
        """Replace the mascot request without blocking input or command dispatch"""
        self.clear_mascot()
        self._mascot_question = question
        self._mascot_task = self.app.create_background_task(coroutine=request)
        self._mascot_task.set_name("mascot-poke")
        self.invalidate()

    async def mascot_think(self, question: str, phrase: str) -> None:
        """Animate a waiting phrase beneath the mascot prompt"""
        dot_count = 1

        while self._mascot_question == question:
            self._mascot_answer = f"{phrase}{'.' * dot_count}"
            self.invalidate()
            dot_count = dot_count % 3 + 1
            await asyncio.sleep(0.4)

    async def mascot_reveal(self, question: str, text: str) -> None:
        """Stream a mascot answer beneath its prompt"""
        if self._mascot_question != question:
            return

        self._mascot_complete = False
        self._mascot_answer = ""
        self.invalidate()

        # Matches inline mascot emotion tags that are not displayed to the user
        cleaned = re.sub(
            r"\[(?:happy|sad|surprised|wink|neutral)\]",
            "",
            text,
            flags=re.IGNORECASE,
        )
        shown = ""

        for ch in cleaned:
            if self._mascot_question != question:
                return

            shown += ch
            self._mascot_answer = shown
            self.invalidate()

            if shown == cleaned:
                self._mascot_complete = True
                return

            await asyncio.sleep(0.00002)

        self._mascot_complete = True

    def _set_mascot_hint(self, text: str | None) -> None:
        """Store the current mascot input hint"""
        self._mascot_hint = text
        self._mascot_hint_at = time.monotonic()

        self.invalidate()

    def mascot_say(
        self,
        event: str,
        *,
        force: bool = False,
        count: int | None = None,
    ) -> None:
        """Select and display one mascot phrase event"""
        if getattr(self, "mascot_talk", None) is None:
            return

        phrase = self.mascot_talk.pick(event=event, force=force, count=count)

        if phrase:
            self._set_mascot_hint(text=phrase)

    def _on_input_text_changed(self, buf) -> None:
        """Track prompt activity and restore the previous recalled queue draft"""
        if not buf.text:
            if not self._changing_queue_input and self._recalled_queue_count:
                self._recalled_queue_count -= 1

            if self._recalled_queue_drafts and not self._changing_queue_input:
                recalled = self._recalled_queue_drafts.pop()
                self._changing_queue_input = True
                buf.text = recalled
                buf.cursor_position = len(recalled)
                self._changing_queue_input = False

            return

        now = time.monotonic()

        if self._mascot_sleeping:
            self._mascot_sleeping = False
            self.mascot_say(event="wake", force=True)

        self._mascot_active_at = now

    def _on_completions_changed(self, _buf) -> None:
        """Schedule redraw after asynchronous completion updates"""
        loop = self._loop

        if loop is None or loop.is_closed():
            self.invalidate()
            return

        loop.call_soon(self.invalidate)

    def _restart_completion(self) -> None:
        """Restart completion after non-insert buffer edits"""
        buf = self.input_buffer

        if buf.completer is None or not buf.complete_while_typing():
            return

        if self.overlay is not None or not buf.text:
            return

        buf.start_completion(select_first=False)

    def _on_overlay_text(self, _buf) -> None:
        """Forward overlay-buffer text changes"""
        if self.overlay is not None:
            self.overlay.on_text_changed(self.overlay_buffer.text)
            self.invalidate()




    def _submit_text(self, text: str) -> None:
        """Normalize and queue one prompt submission"""
        cleaned = text.strip()

        if not cleaned:
            return

        self._notice_text = ""

        if cleaned.startswith("/"):
            kind = SUBMIT_SLASH
        else:
            kind = SUBMIT_USER

        history_text = cleaned
        blocks: dict[str, str] = {}

        if self.submission_history_transform is not None:
            history_text, blocks = self.submission_history_transform(cleaned)

        submitted = cleaned

        if self.submission_text_transform is not None:
            submitted = self.submission_text_transform(cleaned)

        submitted = self.input_buffer.history.resolve(string=submitted)
        self.submissions.put_nowait((kind, submitted))

        if kind == SUBMIT_USER:
            if self._mascot_complete:
                self.clear_mascot()

            self._set_mascot_hint(text=None)

            try:
                latest = next(
                    iter(self.input_buffer.history.load_history_strings()), None
                )

                latest_full = self.input_buffer.history.resolve(string=latest or "")

                if latest_full != submitted:
                    self.input_buffer.history.append_entry(
                        string=submitted,
                        display=history_text,
                        blocks=blocks,
                    )
            except OSError:
                logger.debug("history append failed", exc_info=True)

        self._trim_history()
        self.input_buffer.reset()

    def _trim_history(self) -> None:
        """Remove prompt history older than seven days"""
        try:
            if not _prune_history_file(path=self._history_file):
                return

            history = self.input_buffer.history
            entries = list(history.load_history_strings())
            lock = getattr(history, "_lock", None)

            if lock is None:
                history._loaded_strings[:] = entries
            else:
                with lock:
                    history._loaded_strings[:] = entries
        except OSError:
            logger.debug("history prune failed", exc_info=True)

    def invalidate(self) -> None:
        """Request an application redraw"""
        if self.app is not None:
            self.app.invalidate()

    def _style(self) -> Style:
        """Build the prompt-toolkit style from the active theme"""

        def mix(a: str, b: str, k: float) -> str:
            """Interpolate two validated RGB hex colors"""
            ca = [int(a[i : i + 2], 16) for i in (1, 3, 5)]
            cb = [int(b[i : i + 2], 16) for i in (1, 3, 5)]
            return "#" + "".join(
                f"{round(x + (y - x) * k):02x}"
                for x, y in zip(ca, cb, strict=True)
            )

        return Style.from_dict(
            {
                "frame": t(role="muted"),
                "status": f"bold {t(role='fg_primary')}",
                "mode": f"bold {t(role='accent')}",
                "arrow": f"bold {t(role='success')}",
                "hint": t(role="dim_text"),
                "queue.card.1": (
                    f"{t(role='fg_primary')} "
                    f"bg:{mix(a=t(role='bg_output'), b=t(role='bg_select'), k=0.35)}"
                ),
                "queue.card.2": (
                    f"{t(role='fg_primary')} "
                    f"bg:{mix(a=t(role='bg_output'), b=t(role='bg_select'), k=0.65)}"
                ),
                "queue.card.3": f"{t(role='fg_primary')} bg:{t(role='bg_select')}",
                "queue.summary": f"italic {t(role='dim_text')}",
                "queue.hint": t(role="dim_text"),
                "row": t(role="accent"),
                "row.sel": f"bold {t(role='fg_primary')} bg:{t(role='bg_select')}",
                "row.summary": f"italic {t(role='dim_text')}",
                "goal": t(role="dim_text"),
                "goal.sel": f"bold {t(role='fg_primary')} bg:{t(role='bg_select')}",
                "goal.checking": (
                    f"{t(role='fg_primary')} "
                    f"bg:{mix(a=t(role='bg_output'), b=t(role='warning'), k=0.18)}"
                ),
                "goal.checking.sel": (
                    f"bold {t(role='fg_primary')} "
                    f"bg:{mix(a=t(role='bg_select'), b=t(role='warning'), k=0.22)}"
                ),
                "goal.fail": (
                    f"{t(role='fg_primary')} "
                    f"bg:{mix(a=t(role='bg_output'), b=t(role='error'), k=0.18)}"
                ),
                "goal.fail.sel": (
                    f"bold {t(role='fg_primary')} "
                    f"bg:{mix(a=t(role='bg_select'), b=t(role='error'), k=0.22)}"
                ),
                "bar-filled": t(role="bar_filled"),
                "bar-empty": t(role="muted"),
                "auto-suggestion": t(role="dim_alt"),
                "mascot": t(role="accent"),
                "mascot.hint": f"italic {t(role='dim_alt')}",
                "mascot.answer": t(role="dim_text"),
                "mascot.answer.bold": (
                    f"bold {mix(a=t(role='dim_text'), b=t(role='fg_primary'), k=0.6)}"
                ),
                "completion-menu": "bg:default noinherit",
                "completion-menu.completion": f"bg:default {t(role='dim_alt')} noinherit",
                "completion-menu.completion.current": f"bg:default {t(role='accent')} noinherit",
                "completion-menu.meta.completion": f"bg:default {t(role='dim_alt')} noinherit",
                "completion-menu.meta.completion.current": f"bg:default {t(role='accent')} noinherit",
                "scrollbar.background": "bg:default noinherit",
                "scrollbar.button": "bg:default noinherit",
            }
        )

    async def _ticker(self) -> None:
        """Drive time-dependent shell updates"""
        while not self._stopped.is_set():
            if self._confirm_exit_until is not None:
                if time.monotonic() >= self._confirm_exit_until:
                    self._confirm_exit_until = None

                self.invalidate()
                await asyncio.sleep(0.1)
            elif self._animating():
                self.invalidate()
                await asyncio.sleep(0.1)
            elif getattr(self, "mascot_talk", None) is not None and self.overlay is None:
                from ui import mascot_hooks

                mascot_hooks.check_slow_response()
                now_m = time.monotonic()
                idle_sec = now_m - self._mascot_active_at
                session_hour = int((now_m - self._mascot_session_started) / 3600)
                # Mascot ambient interval check in seconds
                ambient_due = now_m - self._mascot_hint_at >= 8 * 60.0

                if idle_sec >= self.mascot_idle_sec:
                    if not self._mascot_sleeping:
                        self._mascot_sleeping = True
                        self._mascot_session_hour = session_hour
                        self.mascot_say(event="sleep")
                elif session_hour >= 2 and session_hour > self._mascot_session_hour:
                    self._mascot_session_hour = session_hour
                    self.mascot_say(event="long_session", count=session_hour)
                elif ambient_due:
                    self.mascot_say(event="ambient")

                await asyncio.sleep(1.0)
            else:
                await asyncio.sleep(0.25)

    def start(self) -> asyncio.Task:
        """Start the persistent prompt-toolkit application"""
        base_input = wrap_input_for_focus_tracking(base_input=create_input())

        if base_input is not None:
            bind_focus_reporting_to_raw_mode(base_input=base_input)

        self.app = Application(
            layout=self.layout,
            key_bindings=self.kb,
            style=self._style(),
            color_depth=self.color_depth,
            full_screen=False,
            mouse_support=Condition(
                func=lambda: self._active_layout_container() is self._poke_pane
                and self._poke_pane._overflowing
            ),
            erase_when_done=False,
            refresh_interval=0,
            input=base_input,
        )
        self.app.ttimeoutlen = 0.05
        self.app.timeoutlen = 0.12
        Shell.set_instance(shell=self)
        self._loop = asyncio.get_event_loop()
        self._ticker_task = asyncio.create_task(self._ticker(), name="shell-ticker")
        app_task = asyncio.create_task(self.app.run_async(), name="shell-app")
        return app_task

    def print_exit_notice(self, text: str) -> None:
        """Replace the input frame with a final message"""
        rows = self._input_height() + 2 * self._frame_height() + self._below_height() + 1
        sys.__stdout__.write(f"\r\x1b[{max(1, rows)}A\x1b[J")
        sys.__stdout__.write(str(text) + "\n")
        sys.__stdout__.flush()

    async def stop(self) -> None:
        """Stop ticker and application tasks"""
        self._stopped.set()
        self.clear_mascot()

        if self._ticker_task is not None:
            self._ticker_task.cancel()

        if self._static_queue:
            self._static_flush_pending = False
            self._drain_static()

        if self.app is not None:
            self.app.exit()




def get_shell() -> Shell | None:
    """Return the active process-wide shell"""
    return Shell.instance()


def print_static(renderable: Any) -> None:
    """Print one renderable into terminal scrollback"""
    sh = Shell.instance()

    if sh is not None:
        sh.print_static(renderable=renderable)
        return

    Console(file=sys.__stdout__, force_terminal=True).print(renderable)


def ensure_static_blank() -> None:
    """Ensure scrollback currently ends with a blank row"""
    sh = Shell.instance()

    if sh is not None:
        sh.ensure_static_blank()
        return

    Console(file=sys.__stdout__, force_terminal=True).print()
