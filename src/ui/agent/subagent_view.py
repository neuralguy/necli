"""Render subagent activity rows and interactive overlays

Objects:
    _RUN_SEQ - Allocates stable identifiers for subagent tracker runs
    _RUN_OBSERVERS - Stores callbacks notified when a subagent tracker starts

Classes:
    ToolEvent - Stores one tool activity event for a subagent
    SubagentBuffer - Stores and renders one subagent's live execution state
        __init__ - Initializes one subagent execution buffer
        bind_change - Binds the callback invoked whenever displayed state changes
        bind_cancel - Binds cancellation to the asyncio task executing this subagent
        bind_usage - Binds token accounting to each model response
        request_cancel - Cancels this subagent or removes it from the queue before launch
        _changed - Advances the revision and notifies the bound change callback
        _mark_activity - Records the current monotonic time as live activity
        elapsed - Returns active elapsed seconds for this subagent
        on_queued - Marks the subagent as queued without starting its activity clock
        on_start - Marks the subagent as starting and begins its activity clock
        on_chunk - Updates the current streamed response text
        on_tool_start - Records the start of one tool call
        on_tool_done - Records completion of the most recently started tool call
        on_iteration - Advances to a new model iteration and preserves prior streamed text
        on_usage - Updates active and cumulative token usage from one model response
        on_done - Marks the subagent complete and preserves its final response
        on_error - Marks the subagent failed with an error message
        execution_lines - Builds compact execution-log rows for one subagent
        _status_glyph - Returns the status glyph and Rich style for this subagent
        _head_left - Builds the left portion of the detailed subagent heading
        _timer - Formats the current elapsed time for the detail heading
        _emoji_trail - Builds a right-aligned trail of recent tool status icons
        _action_line - Builds the current action or completion summary row
        token_metrics - Formats cache, input, and output counts for compact rows
        render_block - Builds the detailed multi-line status block for this subagent
        render_agent_row - Builds one stable agent row for the right-hand phase panel
    SubagentTracker - Coordinates subagent rows, summaries, and overlays
        __init__ - Initializes a tracker for one group of subagent buffers
        running - Returns whether this tracker is actively attached to the shell
        name - Returns the display name of this tracker run
        _throttled_invalidate - Marks attached rows dirty for the periodic redraw ticker
        _tick - Invalidates attached rows at most once per second while active
        start - Attaches this tracker to the active shell and starts redraw updates
        stop - Detaches this tracker and prints its final compact summary once
        cancel_all - Cancels every unfinished subagent in this tracker run
        row_label - Builds the compact run summary shown beneath the input area
        agent_row_label - Builds one stable row for an independently attached subagent
        render_summary - Renders the final compact summary printed when tracking stops
        open_table - Opens the interactive swarm table from the attached row callback
        open_agent - Opens the interactive execution log for one attached subagent row
        _show_table - Opens the swarm overlay through the shared overlay runner
        _show_overlay - Runs one subagent overlay with an explicit redraw ticker
        _seen_phases - Returns unique phase names in first-seen order
        phase_names - Returns display phases with one synthetic phase when absent
        phase_buffers - Returns the buffers belonging to one display phase
        active_phase - Returns the first unfinished phase or the final completed phase
        _total_elapsed - Returns wall-clock elapsed time across the full tracker run
        _fmt_clock - Formats elapsed seconds for compact tracker metrics
        render_view - Renders the two-panel phase and agent view for this run
        _phase_panel - Renders the left panel containing phase status rows
        _agents_panel - Renders the right panel containing agents for one phase
        _detail_panel - Renders the optional detailed panel for one selected subagent
    AgentOverlay - Shows the live execution log for one subagent
        __init__ - Initializes an overlay for one tracked subagent buffer
        version - Returns the render version used by overlay invalidation
        render - Renders the current paged execution log
        hint - Returns the key-hint text for the agent overlay
        handle_key - Handles navigation and cancellation keys for the agent overlay
    SwarmOverlay - Shows interactive phase and agent navigation for one run
        __init__ - Initializes the interactive swarm overlay
        version - Returns the render version used by overlay invalidation
        _phase - Returns the currently selected phase
        _visible - Returns subagent buffers visible in the selected phase
        _layout - Returns the agent row budget and whether details fit on screen
        _expand_rows - Returns rows consumed by the expanded selected-agent detail
        render - Renders the current interactive swarm table
        hint - Returns key hints for the interactive swarm table
        handle_key - Handles navigation and actions for the swarm overlay
        _open_selected_agent - Opens the selected subagent in a nested execution-log overlay
        _show_selected_agent - Runs the nested execution-log overlay for one selected subagent
        _switch_phase - Moves the phase selection by one signed delta

Functions:
    _w - Returns the subagent render width capped by terminal width
    _one_line - Normalizes text to one whitespace-collapsed line
    _wrap_words - Wraps plain text at word boundaries
    _wrap_preserve - Wraps text while preserving explicit line boundaries
    _term_rows - Returns the current terminal row count
    _short - Clips text to a character limit with an ellipsis
    _viewport - Calculates a centered visible range for a bounded row budget
    _derive_run_name - Derives a compact run name from phases or the first prompt
    add_run_observer - Registers a callback for newly started subagent runs
    register_tracker - Notifies observers about a newly started tracker
    _follow_anchor - Selects the first unfinished subagent as the follow anchor
    _detail_tail - Builds detailed rows for the selected subagent
    _overlay_ticker - Invalidates the shell while a subagent overlay is open
"""

import asyncio
import itertools
import shutil
import textwrap
import time
from contextlib import suppress
from dataclasses import dataclass

from rich.console import Group
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from agent.working import _cache_read_part
from config.i18n import format_duration, plural
from config.i18n import t as tr
from config.logger import logger
from config.themes import t
from config.ui import ui
from tools.runtime.cancellation import CancellationScope
from ui.agent.tool_view import tool_title_arg
from ui.formatting import format_tokens as _fmt_tokens
from ui.overlay import Overlay
from ui.rows import RowGroup
from ui.shell import get_shell
from ui.text_layout import clip_visible, visible_width, wrap_visible


def _w() -> int:
    """Return the configured subagent width capped by terminal width"""
    cap = int(ui.get("subagent.max_width", 0))
    term = shutil.get_terminal_size((80, 24)).columns

    if cap <= 0:
        return term

    return min(cap, term)


def _one_line(text: str) -> str:
    """Normalize text to one whitespace-collapsed line"""
    return " ".join(text.split())


@dataclass
class ToolEvent:
    """Store one tool activity event for a subagent"""

    tool_name: str
    command: str
    emoji: str = "•"
    status: str = "running"
    elapsed: float = 0.0
    iteration: int = 0
    output: str = ""


class SubagentBuffer:
    """Store and render the live execution state of one subagent"""

    def __init__(
        self,
        index: int,
        prompt: str,
        model_label: str = "",
        preset: str = "",
        depends_on: list | None = None,
        phase: str = "",
        label: str = "",
        role: str = "",
    ):
        """Initialize one subagent execution buffer"""
        self.index = index
        self.prompt = prompt
        self.model_label = model_label
        self.preset = preset
        self.role = role
        self.depends_on = list(depends_on or [])
        self.phase = phase
        self.label = label
        self.streaming_text = ""
        self.response_history: dict[int, str] = {}
        self.tool_events: list[ToolEvent] = []
        self.iteration = 0
        self.revision = 0
        self._on_change = None
        self._cancel_callback = None
        self._usage_callback = None
        self.cancel_scope = CancellationScope()
        self.cancel_requested = False
        self.in_tool_thread = False
        self.status = "queued"
        self.error: str | None = None
        self.activity_start_time: float | None = None
        self.activity_end_time: float | None = None
        self.files_changed = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.cache_read_tokens = 0

    def bind_change(self, callback) -> None:
        """Bind the callback invoked whenever displayed state changes"""
        self._on_change = callback

    def bind_cancel(self, callback) -> None:
        """Bind cancellation to the asyncio task executing this subagent"""
        self._cancel_callback = callback

    def bind_usage(self, callback) -> None:
        """Bind token accounting to each model response"""
        self._usage_callback = callback

    def request_cancel(self) -> bool:
        """Cancel this subagent or remove it from the queue before launch"""
        if self.status in ("done", "error"):
            return False

        self.cancel_requested = True
        self.cancel_scope.cancel()
        callback = self._cancel_callback

        if callback is None:
            self.on_error(error=tr(key="subagent.cancelled"))
        else:
            was_in_tool = self.in_tool_thread
            self.status = "stopping"
            self._changed()
            callback(was_in_tool)

        return True

    def _changed(self) -> None:
        """Advance the revision and notify the bound change callback"""
        self.revision += 1

        if self._on_change is not None:
            self._on_change()

    def _mark_activity(self) -> None:
        """Record the current monotonic time as live activity"""
        now = time.monotonic()

        if self.activity_start_time is None:
            self.activity_start_time = now

        self.activity_end_time = now

    @property
    def elapsed(self) -> float:
        """Return live elapsed seconds while running and frozen time after finish"""
        if self.activity_start_time is None:
            return 0.0

        if self.status in ("done", "error"):
            end = self.activity_end_time or time.monotonic()
        else:
            end = time.monotonic()

        return end - self.activity_start_time

    def on_queued(self):
        """Mark the subagent as queued without starting its activity clock"""
        self.status = "queued"
        self._changed()

    def on_start(self):
        """Mark the subagent as starting and begin its activity clock"""
        self._mark_activity()
        self.status = "starting"
        self._changed()

    def on_chunk(self, text: str):
        """Update the current streamed response text"""
        self._mark_activity()
        self.streaming_text = text
        self.status = "streaming"
        self._changed()

    def on_tool_start(self, tool_name: str, command: str, args: dict | None = None):
        """Record the start of one tool call"""
        self._mark_activity()
        self.status = "tools"
        hint = ""

        if args:
            if tool_name == "shell":
                cmd = args.get("command") or command

                if cmd:
                    hint = cmd.splitlines()[0]
            else:
                path = args.get("path")

                if path is None:
                    paths_val = args.get("paths")

                    if paths_val is not None:
                        path = paths_val

                if isinstance(path, (list, tuple)):
                    names = []

                    for p in path:
                        if isinstance(p, str):
                            names.append(p)
                        elif isinstance(p, dict):
                            names.append(str(p.get("path", p)))

                    hint = ", ".join(names[:3])

                    if len(names) > 3:
                        hint += ", …"
                elif path:
                    hint = str(path)
                else:
                    _arg_key = tool_title_arg(tool_name=tool_name)

                    if _arg_key:
                        val = args.get(_arg_key)

                        if isinstance(val, list):
                            items = [clip_visible(s=str(v), width=60) for v in val[:3]]
                            hint = ", ".join(items)

                            if len(val) > 3:
                                hint += ", …"
                        elif val:
                            hint = clip_visible(s=str(val), width=80)

        self.tool_events.append(
            ToolEvent(
                tool_name=tool_name,
                command=hint or command,
                emoji=(ui.tool(name=tool_name).get("emoji") or "•").strip() or "•",
                iteration=self.iteration,
            )
        )
        self._changed()

    def on_tool_done(self, elapsed: float = 0.0, error: bool = False, output: str = ""):
        """Record completion of the most recently started tool call"""
        self._mark_activity()

        if self.tool_events:
            ev = self.tool_events[-1]

            if error:
                ev.status = "error"
            else:
                ev.status = "done"

            ev.elapsed = elapsed

            if error:
                ev.output = output[:2000]

            else:
                ev.output = ""

        self._changed()

    def on_iteration(self, n: int):
        """Advance to a new model iteration and preserve prior streamed text"""
        if self.streaming_text.strip() and n != self.iteration:
            self.response_history[self.iteration] = self.streaming_text
            self.streaming_text = ""

        self.iteration = n
        self._changed()

    def on_usage(self, usage_metadata: dict | None) -> None:
        """Update active token usage from one model response"""
        if not usage_metadata:
            return

        inp = int(
            usage_metadata.get("input_tokens", 0)
            or usage_metadata.get("prompt_tokens", 0)
            or 0
        )
        out = int(
            usage_metadata.get("output_tokens", 0)
            or usage_metadata.get("completion_tokens", 0)
            or 0
        )
        total = int(usage_metadata.get("total_tokens", 0) or 0) or (inp + out)
        self.input_tokens += inp
        self.output_tokens += out
        self.total_tokens += total
        self.cache_read_tokens += _cache_read_part(usage=usage_metadata)

        if self._usage_callback is not None:
            self._usage_callback(inp, out)

        self._changed()

    def on_done(self, response: str):
        """Mark the subagent complete and preserve its final response"""
        self._mark_activity()

        if response and not self.streaming_text.strip():
            self.streaming_text = response

        self.status = "done"
        self._changed()

    def on_error(self, error: str):
        """Mark the subagent failed with an error message"""
        self._mark_activity()
        self.status = "error"
        self.error = error
        self._changed()

    def execution_lines(self, width: int) -> list[Text]:
        """Build compact execution-log rows for one subagent"""
        width = max(20, width)
        out: list[Text] = []
        out.append(Text("Task", style=f"bold {t(role='accent')}"))
        out.extend(
            Text("  " + line, style=t(role="fg_primary"))
            for line in _wrap_preserve(text=self.prompt.strip() or "(empty)", width=width)
        )

        responses = dict(self.response_history)

        if self.streaming_text.strip():
            responses[self.iteration] = self.streaming_text

        iterations = sorted(set(responses) | {ev.iteration for ev in self.tool_events})
        response_header_shown = False

        for iteration in iterations:
            events = [item for item in self.tool_events if item.iteration == iteration]
            response = responses.get(iteration, "").strip()

            if response:
                is_response = iteration == self.iteration and not events

                if is_response:
                    if not response_header_shown:
                        out.extend(
                            [Text(""), Text("Response", style=f"bold {t(role='accent')}")]
                        )
                        response_header_shown = True

                    out.extend(
                        Text("  " + line, style=t(role="fg_primary"))
                        for line in _wrap_preserve(text=response, width=max(12, width - 2))
                    )
                else:
                    thought = Text("  ⋯ ", style=t(role="dim_alt"))
                    thought.append(_one_line(text=response), style=t(role="dim_text"))
                    thought.truncate(width, overflow="ellipsis")
                    out.append(thought)

            for ev in events:
                if ev.status == "done":
                    mark = "✓"
                    style = t(role="success")
                elif ev.status == "error":
                    mark = "✗"
                    style = t(role="error")
                else:
                    mark = "◯"
                    style = t(role="magenta")

                label = str(ui.tool(name=ev.tool_name).get("label") or ev.tool_name)
                detail = _one_line(text=ev.command)

                if ev.status == "error" and ev.output.strip():
                    reason = _one_line(text=ev.output)

                    if detail:
                        detail = f"{detail} — {reason}"
                    else:
                        detail = reason

                if ev.status != "running":
                    elapsed = "  " + format_duration(
                        seconds=ev.elapsed,
                        decimal_seconds=True,
                    )
                else:
                    elapsed = ""

                line = Text(f"  {mark} {ev.emoji} {label}", style=style)
                detail_budget = (
                    width - visible_width(s=line.plain) - visible_width(s=elapsed) - 2
                )

                if detail and detail_budget >= 4:
                    detail_text = Text(detail, style=t(role="dim_text"))
                    detail_text.truncate(detail_budget, overflow="ellipsis")
                    line.append("  ")
                    line.append_text(detail_text)

                line.append(elapsed, style="dim")
                line.truncate(width, overflow="ellipsis")
                out.append(line)

        if self.error:
            out.append(Text(""))
            out.extend(
                Text("Error: " + line, style=t(role="error"))
                for line in _wrap_preserve(text=self.error, width=width)
            )

        if len(out) <= 2:
            out.append(Text("  " + tr(key="subagent.no_output"), style="dim"))

        return out


    def _status_glyph(self) -> tuple[str, str]:
        """Return the status glyph and Rich style for this subagent"""
        if self.status == "done":
            return "\u2713", f"bold {t(role='success')}"

        if self.status == "error":
            return "\u2717", "bold red"

        return "\u25ef", "dim"

    def _head_left(self) -> Text:
        """Build the left portion of the detailed subagent heading"""
        glyph, gstyle = self._status_glyph()

        if self.status == "done":
            head_style = f"bold {t(role='success')}"
        elif self.status == "error":
            head_style = "bold red"
        else:
            head_style = f"bold {t(role='magenta')}"

        txt = Text()
        txt.append(f"{glyph} ", style=gstyle)
        name = self.label or f"Sub{self.index + 1}"
        txt.append(f"🤖 {name}", style=head_style)
        label = self.preset

        if self.phase:
            txt.append(f" \u00b7 {self.phase}", style=t(role="accent"))

        if label:
            txt.append(f" \u00b7 {label}", style=t(role="purple"))

        if self.role:
            txt.append(f" · {self.role}", style="dim")

        if self.model_label:
            txt.append(f" \u00b7 {self.model_label}", style="dim")

        if self.depends_on:
            deps = ",".join(str(d) for d in self.depends_on)
            txt.append(f" \u00b7 \u2937 {deps}", style="dim")

        return txt

    def _timer(self) -> str:
        """Format the current elapsed time for the detail heading"""
        return f"\u23f1 {format_duration(seconds=self.elapsed)}"

    def _emoji_trail(self, budget: int = 36) -> Text:
        """Build a right-aligned trail of recent tool status icons"""
        evs = self.tool_events

        if not evs:
            return Text("")

        budget = max(0, budget)
        token_w = 3
        used = 0
        count = 0

        for _ in reversed(evs):
            if used + token_w > budget:
                break

            used += token_w
            count += 1

        if count < len(evs):
            while count > 0 and used + 2 > budget:
                used -= token_w
                count -= 1

        if count:
            shown = evs[-count:]
        else:
            shown = []

        trail = Text()

        if len(evs) > len(shown):
            trail.append("\u2026 ", style="dim")

        for ev in shown:
            if ev.status == "done":
                trail.append(f"\u2713{ev.emoji} ", style=t(role="success"))
            elif ev.status == "error":
                trail.append(f"\u2717{ev.emoji} ", style=t(role="error"))
            else:
                trail.append(f"\u25ef{ev.emoji} ", style="dim")

        return trail

    def _action_line(self) -> Text:
        """Build the current action or completion summary row"""
        txt = Text()

        if self.status == "done":
            tail = f"done \u00b7 {self.iteration} iter"

            if self.files_changed:
                tail += f" \u00b7 {self.files_changed} files"

            txt.append(tail, style="dim")
        elif self.status == "error":
            err = clip_visible(s=self.error or "unknown", width=80)
            txt.append(f"error \u2014 {err}", style=t(role="error"))
        elif self.status == "streaming":
            lines = self.streaming_text.count("\n") + 1
            txt.append(
                f"iter {self.iteration + 1} \u2014 streaming ({lines} lines)",
                style="dim",
            )
        elif self.status == "tools":
            if self.tool_events:
                last = self.tool_events[-1]
            else:
                last = None

            if last and last.status == "running":
                cmd = ""

                if last.command:
                    if last.tool_name == "shell":
                        prefix = "$ "
                    else:
                        prefix = ""

                    cmd = f" {prefix}{clip_visible(s=last.command.strip(), width=48)}"

                txt.append(f"iter {self.iteration + 1} \u2014 ", style="dim")
                txt.append(f"{last.emoji} {last.tool_name}", style=t(role="magenta"))
                txt.append(cmd, style="dim")
            else:
                txt.append(f"iter {self.iteration + 1}", style="dim")
        elif self.status == "queued":
            txt.append(tr(key="subagent.queued"), style="dim")
        else:
            txt.append("starting", style="dim")

        return txt

    def token_metrics(self) -> str:
        """Format cache, input, and output token counts like the turn status header"""
        return (
            f"c{_fmt_tokens(n=self.cache_read_tokens)} "
            f"\u2191{_fmt_tokens(n=self.input_tokens)} "
            f"\u2193{_fmt_tokens(n=self.output_tokens)}"
        )

    def render_block(self, width: int) -> list[Text]:
        """Build the detailed multi-line status block for this subagent"""
        lines: list[Text] = []

        head = self._head_left()
        right = f"{_fmt_tokens(n=self.total_tokens)} tok · {self._timer()}"
        gap = width - visible_width(s=head.plain) - visible_width(s=right)

        if gap < 1:
            avail = max(4, width - visible_width(s=right) - 1)
            head.truncate(avail, overflow="ellipsis")
            gap = max(
                1,
                width - visible_width(s=head.plain) - visible_width(s=right),
            )

        head.append(" " * gap)
        head.append(right, style="dim")
        lines.append(head)

        n_prompt = max(1, int(ui.get("subagent.prompt_lines", 2)))
        wrapped = _wrap_words(text=self.prompt.strip(), width=width - 2)
        shown = wrapped[:n_prompt]
        truncated = len(wrapped) > n_prompt

        for idx, ln in enumerate(shown):
            if truncated and idx == len(shown) - 1:
                ln = clip_visible(s=ln, width=max(0, width - 2))

            lines.append(Text(f"  {ln}", style="dim"))

        action = self._action_line()
        action_prefixed = Text("  ")
        action_prefixed.append_text(action)
        trail = self._emoji_trail(
            budget=width - visible_width(s=action_prefixed.plain) - 1
        )

        if trail.plain:
            gap = (
                width
                - visible_width(s=action_prefixed.plain)
                - visible_width(s=trail.plain)
            )
            gap = max(gap, 1)
            action_prefixed.append(" " * gap)
            action_prefixed.append_text(trail)

        lines.append(action_prefixed)
        return lines

    def render_agent_row(self, width: int) -> Text:
        """Build one stable agent row for the right-hand phase panel"""
        glyph, gstyle = self._status_glyph()

        metrics = Text()

        if self.total_tokens:
            metrics.append(f"{_fmt_tokens(n=self.total_tokens)} tok", style="dim")
        else:
            metrics.append("0 tok", style="dim")

        n_tools = len(self.tool_events)

        if n_tools:
            metrics.append(
                f" · {n_tools} {plural(n_tools, 'tool', 'tools')}", style="dim"
            )

        metrics.append(f" · {format_duration(seconds=self.elapsed)}", style="dim")

        name = self.label or f"Sub{self.index + 1}"
        left = Text()
        left.append(f"{glyph} ", style=gstyle)

        if self.status == "done":
            name_style = f"bold {t(role='success')}"
        elif self.status == "error":
            name_style = "bold red"
        else:
            name_style = f"bold {t(role='magenta')}"

        left.append(name, style=name_style)

        if self.role:
            left.append(f" · {self.role}", style="dim")

        if self.model_label:
            left.append(f"  {self.model_label}", style="dim")

        gap = width - visible_width(s=left.plain) - visible_width(s=metrics.plain)

        if gap < 1:
            avail = max(4, width - visible_width(s=metrics.plain) - 1)
            left.truncate(avail, overflow="ellipsis")
            gap = max(
                1,
                width - visible_width(s=left.plain) - visible_width(s=metrics.plain),
            )

        left.append(" " * gap)
        left.append_text(metrics)
        left.truncate(width, overflow="ellipsis")
        return left


def _wrap_words(text: str, width: int) -> list[str]:
    """Wrap plain text at word boundaries and split overlong words"""
    if not text:
        return [""]

    width = max(8, width)
    words = text.split()
    lines: list[str] = []
    cur = ""

    for word in words:
        wrapped_word = wrap_visible(text=word, width=width)

        if len(wrapped_word) > 1:
            if cur:
                lines.append(cur)
                cur = ""

            lines.extend(wrapped_word[:-1])
            word = wrapped_word[-1]

        if not cur:
            cur = word
        elif visible_width(s=cur) + 1 + visible_width(s=word) <= width:
            cur += f" {word}"
        else:
            lines.append(cur)
            cur = word

    if cur:
        lines.append(cur)

    return lines or [""]


def _wrap_preserve(text: str, width: int) -> list[str]:
    """Wrap text while preserving explicit line boundaries"""
    width = max(8, width)
    lines: list[str] = []

    for raw in text.splitlines() or [""]:
        if not raw:
            lines.append("")
        else:
            lines.extend(textwrap.wrap(raw, width=width, break_long_words=True) or [""])

    return lines


_RUN_SEQ = itertools.count(1)


def _term_rows() -> int:
    """Return the current terminal row count"""
    return shutil.get_terminal_size((80, 24)).lines


def _short(text: str, limit: int) -> str:
    """Clip text to a character limit with an ellipsis"""
    text = text.strip()

    return clip_visible(s=text, width=limit)


def _viewport(total: int, budget: int, anchor: int) -> tuple[int, int]:
    """Return a centered visible row range for a bounded row budget"""
    if budget <= 0 or total <= budget:
        return 0, total

    usable = max(1, budget - 1)
    start = max(0, min(anchor - usable // 2, total - usable))
    return start, start + usable


def _derive_run_name(buffers: list[SubagentBuffer]) -> str:
    """Derive a compact run name from phases or the first prompt"""
    phases: list[str] = []

    for b in buffers:
        if b.phase and b.phase not in phases:
            phases.append(b.phase)

    if len(phases) == 1:
        return _short(text=phases[0], limit=28)

    head = ""

    if buffers:
        lines = buffers[0].prompt.strip().splitlines()

        if lines:
            head = lines[0].lstrip("#*-— ").strip()

    words = head.split()

    if words:
        return _short(text=" ".join(words[:4]), limit=28)

    return "subagents"


_RUN_OBSERVERS: list = []


def add_run_observer(callback) -> None:
    """Register a callback that observes newly started subagent runs"""
    if callback not in _RUN_OBSERVERS:
        _RUN_OBSERVERS.append(callback)


def register_tracker(tracker: "SubagentTracker") -> None:
    """Notify registered observers about one newly started tracker"""
    for observer in list(_RUN_OBSERVERS):
        observer(tracker)


class SubagentTracker:
    """Coordinate compact subagent rows, summaries, and interactive overlays"""

    def __init__(
        self,
        buffers: list[SubagentBuffer],
        name: str = "",
        *,
        phased: bool = False,
    ):
        """Initialize a tracker for one group of subagent buffers"""
        self._buffers = buffers
        self._seq = next(_RUN_SEQ)
        self._name = name.strip() or _derive_run_name(buffers=buffers)
        self._phased = bool(phased)
        self._row_keys: list[str] = []
        self._shell = None
        self._running = False
        self._stopped = False
        self._overlay_task: asyncio.Task | None = None
        self._ticker_task: asyncio.Task | None = None
        self._dirty = False
        self._last_inv = 0.0

    @property
    def running(self) -> bool:
        """Return whether this tracker is actively attached to the shell"""
        return self._running

    @property
    def name(self) -> str:
        """Return the display name of this tracker run"""
        return self._name


    def _throttled_invalidate(self) -> None:
        """Refresh rows at once for rare events and throttle streaming bursts"""
        now = time.monotonic()

        if now - self._last_inv >= 0.3:
            self._last_inv = now
            self._dirty = False
            sh = self._shell

            if sh is not None:
                sh.invalidate()

            return

        self._dirty = True

    async def _tick(self) -> None:
        """Refresh attached rows twice per second while active"""
        try:
            while True:
                await asyncio.sleep(0.5)
                sh = self._shell

                if sh is None:
                    continue

                if self._dirty or any(
                    b.status not in ("done", "error") for b in self._buffers
                ):
                    self._dirty = False
                    self._last_inv = time.monotonic()
                    sh.invalidate()
        except asyncio.CancelledError:
            return

    def start(self) -> None:
        """Attach this tracker to the active shell and start redraw updates"""
        self._running = True
        register_tracker(tracker=self)
        sh = get_shell()

        if sh is None:
            return

        self._shell = sh

        for buffer in self._buffers:
            buffer.bind_change(self._throttled_invalidate)

        in_loop = True

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            in_loop = False

        if in_loop and (self._ticker_task is None or self._ticker_task.done()):
            self._ticker_task = asyncio.create_task(
                self._tick(), name=f"subagent-ticker-{self._seq}"
            )

        sh.invalidate()

        if self._phased:
            key = f"swarm-{self._seq}"
            self._row_keys.append(key)
            sh.attach_rows(
                key,
                RowGroup(
                    label_fn=self.row_label,
                    open_fn=self.open_table,
                    kind="agent",
                    summary_count=len(self._buffers),
                    cancel_fn=self.cancel_all,
                ),
            )
        else:
            for buffer in self._buffers:
                key = f"subagent-{self._seq}-{buffer.index}"
                self._row_keys.append(key)
                sh.attach_rows(
                    key,
                    RowGroup(
                        label_fn=lambda b=buffer: self.agent_row_label(buffer=b),
                        open_fn=lambda b=buffer: self.open_agent(buffer=b),
                        kind="agent",
                        cancel_fn=lambda b=buffer: b.request_cancel(),
                    ),
                )

    def stop(self) -> None:
        """Detach this tracker and print its final compact summary once"""
        if self._stopped:
            return

        self._stopped = True
        self._running = False
        sh, self._shell = self._shell, None

        for buffer in self._buffers:
            buffer.bind_change(None)

        if self._ticker_task is not None and not self._ticker_task.done():
            self._ticker_task.cancel()

        self._ticker_task = None

        if sh is None:
            return

        for key in self._row_keys:
            sh.detach_rows(key)

        sh.print_block(renderable=self.render_summary())

    def cancel_all(self) -> bool:
        """Cancel every unfinished subagent in this tracker run"""
        cancelled = False

        for buffer in self._buffers:
            if buffer.request_cancel():
                cancelled = True

        return cancelled

    def row_label(self) -> str:
        """Build the compact run summary shown beneath the input area"""
        emoji = str(ui.get("subagent.header_emoji", "◉"))
        total = len(self._buffers)
        done = sum(1 for b in self._buffers if b.status in ("done", "error"))
        parts = [
            f"{emoji} {self._name}",
            tr(key="subagent.agents_n", done=done, total=total),
        ]
        phases = self._seen_phases()

        if phases:
            active = self.active_phase()

            if active in phases:
                idx = phases.index(active) + 1
            else:
                idx = 1

            parts.append(tr(key="subagent.phase_n", i=idx, n=len(phases)))

        failed = sum(1 for b in self._buffers if b.status == "error")

        if failed:
            parts.append(f"✗{failed}")

        queued = sum(1 for b in self._buffers if b.status == "queued")

        if queued:
            parts.append(tr(key="subagent.queued_n", n=queued))

        line = " · ".join(parts)
        limit = max(12, _w() - 4)

        return clip_visible(s=line, width=limit)

    def agent_row_label(self, buffer: SubagentBuffer) -> str:
        """Build one stable row for an independently attached subagent"""
        glyph, _style = buffer._status_glyph()
        name = buffer.label or f"Sub{buffer.index + 1}"
        metrics = f"{buffer.token_metrics()} · {len(buffer.tool_events)} calls · {self._fmt_clock(secs=buffer.elapsed)}"
        left = f"{glyph} ◉ {name}"

        if buffer.role:
            left = f"{left} · {buffer.role}"

        if buffer.model_label:
            left = f"{left} · {buffer.model_label}"

        budget = max(12, _w() - visible_width(s=metrics) - 7)
        left = _short(text=left, limit=budget)
        return f"{left}  {metrics}"

    def render_summary(self) -> Group:
        """Render the final compact summary printed when tracking stops"""
        done = sum(1 for b in self._buffers if b.status == "done")
        failed = sum(1 for b in self._buffers if b.status == "error")

        if failed:
            glyph = "✗"
            style = t(role="error")
        else:
            glyph = "✓"
            style = t(role="success")

        header = Text()
        header.append(f"{glyph} Subagents", style=f"bold {style}")
        header.append(
            f" · {self._name} · {done}/{len(self._buffers)} done", style="dim"
        )

        if failed:
            header.append(f" · {failed} failed", style=t(role="error"))

        header.append(f" · {self._fmt_clock(secs=self._total_elapsed())}", style="dim")
        rows = [header]
        shown = self._buffers[:4]

        for buffer in shown:
            row = Text("   " + ui.get("symbols.summary_prefix", "⎿  "), style="dim")
            row.append(self.agent_row_label(buffer=buffer), style=t(role="dim_text"))
            rows.append(row)

        if len(self._buffers) > len(shown):
            rows.append(
                Text(
                    f"   … +{len(self._buffers) - len(shown)} agents",
                    style="dim italic",
                )
            )

        return Group(*rows)

    def open_table(self) -> None:
        """Open the interactive swarm table from the attached row callback"""
        sh = self._shell

        if sh is None:
            return

        if self._overlay_task is not None and not self._overlay_task.done():
            return

        try:
            self._overlay_task = asyncio.create_task(self._show_table(sh=sh))
        except RuntimeError:
            logger.debug("subagent tracker: no running loop for overlay", exc_info=True)

    def open_agent(self, buffer: SubagentBuffer) -> None:
        """Open the interactive execution log for one attached subagent row"""
        sh = self._shell

        if sh is None:
            return

        if self._overlay_task is not None and not self._overlay_task.done():
            return

        try:
            self._overlay_task = asyncio.create_task(
                self._show_overlay(sh=sh, overlay=AgentOverlay(tracker=self, buffer=buffer)),
            )
        except RuntimeError:
            logger.debug(
                "subagent tracker: no running loop for agent overlay", exc_info=True
            )

    async def _show_table(self, sh) -> None:
        """Open the swarm overlay through the shared overlay runner"""
        await self._show_overlay(sh=sh, overlay=SwarmOverlay(tracker=self))

    async def _show_overlay(self, sh, overlay: Overlay) -> None:
        """Run one subagent overlay with an explicit redraw ticker"""
        ticker = asyncio.create_task(_overlay_ticker(sh=sh))

        try:
            await sh.run_overlay(overlay=overlay)
        finally:
            ticker.cancel()

            with suppress(asyncio.CancelledError):
                await ticker


    def _seen_phases(self) -> list[str]:
        """Return unique phase names in first-seen order"""
        seen: list[str] = []

        for b in self._buffers:
            if b.phase and b.phase not in seen:
                seen.append(b.phase)

        return seen

    def phase_names(self) -> list[str]:
        """Return display phases, using one synthetic phase when absent"""
        return self._seen_phases() or ["Agents"]

    def phase_buffers(self, phase: str) -> list[SubagentBuffer]:
        """Return the buffers belonging to one display phase"""
        if self._seen_phases():
            return [b for b in self._buffers if b.phase == phase]

        return list(self._buffers)

    def active_phase(self) -> str:
        """Return the first unfinished phase or the final completed phase"""
        phases = self.phase_names()

        for ph in phases:
            if not all(b.status in ("done", "error") for b in self.phase_buffers(phase=ph)):
                return ph

        return phases[-1]


    def _total_elapsed(self) -> float:
        """Return wall-clock elapsed time across the full tracker run"""
        starts = [
            b.activity_start_time
            for b in self._buffers
            if b.activity_start_time is not None
        ]

        if not starts:
            return 0.0

        start = min(starts)
        all_done = all(b.status in ("done", "error") for b in self._buffers)

        if all_done:
            ends = [
                b.activity_end_time
                for b in self._buffers
                if b.activity_end_time is not None
            ]

            if ends:
                end = max(ends)
            else:
                end = time.monotonic()
        else:
            end = time.monotonic()

        return max(0.0, end - start)

    @staticmethod
    def _fmt_clock(secs: float) -> str:
        """Format elapsed seconds for compact tracker metrics"""
        return format_duration(seconds=secs)

    def render_view(
        self,
        width: int = 0,
        *,
        phase: str | None = None,
        selected: int | None = None,
        rows_budget: int = 0,
        detail: bool = False,
        expanded: bool = False,
        focus: str = "agents",
    ) -> Group:
        """Render the two-panel phase and agent view for this run"""
        if width > 0:
            width = min(width, _w())
        else:
            width = _w()

        total = len(self._buffers)
        done = sum(1 for b in self._buffers if b.status in ("done", "error"))
        phases = self.phase_names()
        active = self.active_phase()

        if phase in phases:
            shown = phase
        else:
            shown = active

        header = Text("  ")
        header.append("Subagents", style=f"bold {t(role='magenta')}")

        if self._name:
            header.append(f" · {self._name}", style=t(role="accent"))

        right = f"{done}/{total} agents · {self._fmt_clock(secs=self._total_elapsed())}"
        gap = width - visible_width(s=header.plain) - visible_width(s=right)
        gap = max(gap, 1)
        header.append(" " * gap)
        header.append(right, style="dim")

        frame_width = max(40, width - 4)
        left_w = max(18, int(frame_width * 0.22))
        left_panel = self._phase_panel(
            phases=phases,
            active=active,
            shown=shown,
            left_w=left_w,
            cursor=(selected is not None and focus == "phases"),
            rows_budget=rows_budget,
        )

        shown_bufs = self.phase_buffers(phase=shown)
        right_w = max(28, frame_width - left_w - 3)

        if focus == "agents":
            agent_selection = selected
        else:
            agent_selection = None

        right_panel = self._agents_panel(
            shown=shown,
            shown_bufs=shown_bufs,
            right_w=right_w,
            selected=agent_selection,
            rows_budget=rows_budget,
        )

        grid = Table.grid(padding=(0, 1))
        grid.add_column()
        grid.add_column()
        grid.add_row(left_panel, right_panel)

        frame = Panel(
            grid,
            border_style=t(role="accent"),
            padding=(0, 0),
            width=width,
        )

        parts: list = [header, frame]

        if detail and shown_bufs:
            sel = min(max(0, selected or 0), len(shown_bufs) - 1)
            parts.append(
                self._detail_panel(
                    b=shown_bufs[sel],
                    width=width,
                    expanded=expanded,
                )
            )

        return Group(*parts)

    def _phase_panel(
        self,
        phases: list[str],
        active: str,
        shown: str,
        left_w: int,
        cursor: bool,
        rows_budget: int = 0,
    ) -> Panel:
        """Render the left panel containing phase status rows"""
        inner = left_w - 4

        if shown in phases:
            phase_anchor = phases.index(shown)
        else:
            phase_anchor = 0

        p_start, p_end = _viewport(
            total=len(phases),
            budget=rows_budget,
            anchor=phase_anchor,
        )
        phase_lines: list[Text] = []

        for i in range(p_start, p_end):
            ph = phases[i]
            ph_bufs = self.phase_buffers(phase=ph)
            ph_done = sum(1 for b in ph_bufs if b.status in ("done", "error"))
            is_done = bool(ph_bufs) and ph_done == len(ph_bufs) and ph != active

            if is_done:
                marker = "✓ "
                mstyle = f"bold {t(role='success')}"
                name_style = t(role="success")
            elif ph == active:
                marker = "› "
                mstyle = f"bold {t(role='accent')}"
                name_style = f"bold {t(role='accent')}"
            else:
                marker = "  "
                mstyle = "dim"
                name_style = "dim"

            count = f"{ph_done}/{len(ph_bufs)}"
            prefix = f"{marker}{i + 1}. "
            name_budget = max(3, inner - len(prefix) - len(count) - 1)

            if len(ph) <= name_budget:
                name = ph
            else:
                name = ph[: name_budget - 1] + "…"

            gap = max(1, inner - len(prefix) - len(name) - len(count))
            row = Text()
            row.append(marker, style=mstyle)
            row.append(f"{i + 1}. ", style=mstyle)
            row.append(name, style=name_style)
            row.append(" " * gap)
            row.append(count, style="dim")

            if cursor and ph == shown:
                row.style = Style(bgcolor=t(role="bg_select"))

            phase_lines.append(row)

        if p_end - p_start < len(phases):
            phase_lines.append(
                Text(
                    tr(
                        key="subagent.page_range",
                        start=p_start + 1,
                        end=p_end,
                        total=len(phases),
                    ),
                    style="dim",
                )
            )

        return Panel(
            Group(*phase_lines),
            title="Phases",
            title_align="left",
            border_style=t(role="magenta"),
            padding=(0, 1),
            width=left_w,
        )

    def _agents_panel(
        self,
        shown: str,
        shown_bufs: list[SubagentBuffer],
        right_w: int,
        *,
        selected: int | None,
        rows_budget: int,
    ) -> Panel:
        """Render the right panel containing agents for one phase"""
        shown_done = sum(1 for b in shown_bufs if b.status in ("done", "error"))
        row_w = max(20, right_w - 4)

        if selected is not None:
            anchor = selected
        else:
            anchor = _follow_anchor(bufs=shown_bufs)

        start, end = _viewport(
            total=len(shown_bufs),
            budget=rows_budget,
            anchor=anchor,
        )
        agent_lines: list[Text] = []

        for i in range(start, end):
            row = shown_bufs[i].render_agent_row(row_w)

            if selected is not None and i == selected:
                row.pad_right(max(0, row_w - visible_width(s=row.plain)))
                row.style = Style(bgcolor=t(role="bg_select"))

            agent_lines.append(row)

        if not agent_lines:
            agent_lines = [Text("(no agents)", style="dim")]
        elif end - start < len(shown_bufs):
            agent_lines.append(
                Text(
                    tr(
                        key="subagent.page_range",
                        start=start + 1,
                        end=end,
                        total=len(shown_bufs),
                    ),
                    style="dim",
                )
            )

        return Panel(
            Group(*agent_lines),
            title=f"{shown} {shown_done}/{len(shown_bufs)}",
            title_align="left",
            border_style=t(role="accent"),
            padding=(0, 1),
            width=right_w,
        )

    def _detail_panel(self, b: SubagentBuffer, width: int, expanded: bool) -> Panel:
        """Render the optional detailed panel for one selected subagent"""
        pad = tuple(ui.get("paddings.subagent_panel", [0, 1]))

        if len(pad) > 1:
            h_pad = pad[1]
        else:
            h_pad = 1

        # Available detail-panel content width in terminal cells
        inner = max(20, width - 4 - 2 * h_pad)
        lines: list[Text] = list(b.render_block(inner))

        if expanded:
            lines.extend(_detail_tail(b=b, inner=inner))

        if b.status == "error":
            border = "red"
        elif b.status == "done":
            border = t(role="success")
        else:
            border = t(role="magenta")

        return Panel(Group(*lines), border_style=border, padding=pad, width=width)


def _follow_anchor(bufs: list[SubagentBuffer]) -> int:
    """Return the first unfinished subagent index for follow mode"""
    for i, b in enumerate(bufs):
        if b.status not in ("done", "error"):
            return i

    return max(0, len(bufs) - 1)


def _detail_tail(
    b: SubagentBuffer, inner: int, limit: int = 8
) -> list[Text]:
    """Build error, stream, or tool rows for an expanded subagent detail"""
    if b.error:
        return [
            Text(f"  {ln}", style=t(role="error"))
            for ln in _wrap_words(text=b.error.strip(), width=max(8, inner - 2))[:limit]
        ]

    body = [ln for ln in b.streaming_text.splitlines() if ln.strip()]

    if body:
        return [Text(f"  {ln[: inner - 2]}", style="dim") for ln in body[-limit:]]

    out: list[Text] = []

    for ev in b.tool_events[-limit:]:
        if ev.status == "done":
            mark, style = "✓", t(role="success")
        elif ev.status == "error":
            mark, style = "✗", "red"
        else:
            mark, style = "◯", "dim"

        if ev.command:
            cmd = f" {ev.command.strip()}"
        else:
            cmd = ""

        out.append(Text(f"  {mark}{ev.emoji} {ev.tool_name}{cmd}"[:inner], style=style))

    return out or [Text(f"  {tr(key='subagent.no_output')}", style="dim")]


async def _overlay_ticker(sh) -> None:
    """Invalidate the shell while a subagent overlay remains open"""
    while True:
        await asyncio.sleep(0.5)
        sh.invalidate()


class AgentOverlay(Overlay):
    """Show the live execution log for one subagent"""

    expand_height = True
    restore_input_to_bottom = True

    def __init__(self, tracker: SubagentTracker, buffer: SubagentBuffer) -> None:
        """Initialize an overlay for one tracked subagent buffer"""
        super().__init__()
        self._tracker = tracker
        self._buffer = buffer
        self._offset = 0
        self._page = 1
        self._follow = True
        self._total = 0

    def version(self):
        """Return the render version used by overlay invalidation"""
        if self._tracker.running:
            tick = int(time.monotonic() * 2)
        else:
            tick = 0

        return (self._buffer.revision, self._offset, self._follow, tick)

    def render(self, width: int):
        """Render the current paged execution log"""
        if self.shell is not None:
            budget = self.shell.overlay_budget()
        else:
            budget = _term_rows() - 3

        inner = max(20, width - 6)
        lines = self._buffer.execution_lines(inner)
        self._total = len(lines)
        self._page = max(1, budget - 4)
        max_offset = max(0, len(lines) - self._page)

        if self._follow:
            self._offset = max_offset
        else:
            self._offset = max(0, min(self._offset, max_offset))

        visible = lines[self._offset : self._offset + self._page]

        while len(visible) < self._page:
            visible.append(Text(""))

        glyph, _style = self._buffer._status_glyph()
        name = self._buffer.label or f"Sub{self._buffer.index + 1}"
        title = f" {glyph} ◉ {name}"

        if self._buffer.role:
            title = f"{title} · {self._buffer.role}"

        if self._buffer.model_label:
            title = f"{title} · {self._buffer.model_label}"

        title = f"{clip_visible(s=title, width=max(8, width - 2))} "
        metrics = clip_visible(
            s=(
                f"{self._buffer.token_metrics()} · "
                f"{len(self._buffer.tool_events)} calls · "
                f"{self._tracker._fmt_clock(secs=self._buffer.elapsed)}"
            ),
            width=max(8, width - 2),
        )

        if self._buffer.status == "error":
            border = t(role="error")
        elif self._buffer.status == "done":
            border = t(role="success")
        else:
            border = t(role="magenta")

        return Panel(
            Group(*visible),
            title=title,
            title_align="left",
            subtitle=f" {metrics} ",
            subtitle_align="right",
            border_style=border,
            padding=(0, 1),
            width=width,
            height=max(3, budget),
        )

    def hint(self) -> str:
        """Return the key-hint text for the agent overlay"""
        hint = tr(key="subagent.agent_hint")

        if self._buffer.status not in ("done", "error"):
            hint += f" · {tr(key='subagent.cancel_hint')}"

        return hint

    def handle_key(self, key: str, event) -> bool:
        """Handle navigation and cancellation keys for the agent overlay"""
        del event

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "c-x":
            self._buffer.request_cancel()
        elif key in ("up", "k", "c-p"):
            self._follow = False
            self._offset = max(0, self._offset - 1)
        elif key in ("down", "j", "c-n"):
            self._offset += 1

            if self._offset >= max(0, self._total - self._page):
                self._follow = True
        elif key == "pageup":
            self._follow = False
            self._offset = max(0, self._offset - self._page)
        elif key == "pagedown":
            self._offset += self._page
        elif key == "home":
            self._follow = False
            self._offset = 0
        elif key == "end":
            self._follow = True

        return True


class SwarmOverlay(Overlay):
    """Show interactive phase and agent navigation for one subagent run"""

    def __init__(self, tracker: SubagentTracker) -> None:
        """Initialize the interactive swarm overlay"""
        super().__init__()
        self.expand_height = True
        self.restore_input_to_bottom = True
        self._tracker = tracker
        phases = tracker.phase_names()
        active = tracker.active_phase()

        if active in phases:
            self._phase_idx = phases.index(active)
        else:
            self._phase_idx = 0

        self._sel = 0
        self._expanded = False
        self._focus = "agents"
        self._page = 1
        self._agent_overlay_task: asyncio.Task | None = None

    def version(self):
        """Return the render version used by overlay invalidation"""
        if self._tracker.running:
            tick = int(time.monotonic() * 2)
        else:
            tick = 0

        revs = tuple(b.revision for b in self._tracker._buffers)
        return (self._phase_idx, self._sel, self._expanded, self._focus, revs, tick)

    def _phase(self) -> str:
        """Return the currently selected phase"""
        phases = self._tracker.phase_names()
        self._phase_idx = max(0, min(self._phase_idx, len(phases) - 1))
        return phases[self._phase_idx]

    def _visible(self) -> list[SubagentBuffer]:
        """Return subagent buffers visible in the selected phase"""
        return self._tracker.phase_buffers(self._phase())

    def _layout(self) -> tuple[int, bool]:
        """Return the agent row budget and whether details fit on screen"""
        if self.shell is not None:
            available = self.shell.overlay_budget()
        else:
            available = _term_rows() - 3

        available = max(3, available - 2)
        # Fixed table chrome height in terminal rows
        base = 1 + 6
        budget = available - base - 6 - self._expand_rows()

        if budget >= 3:
            return budget, True

        return max(2, available - base), False

    def _expand_rows(self) -> int:
        """Return rows consumed by the expanded selected-agent detail"""
        if not self._expanded:
            return 0

        bufs = self._visible()

        if not bufs:
            return 0

        b = bufs[min(self._sel, len(bufs) - 1)]
        return len(_detail_tail(b=b, inner=max(20, _w() - 6)))

    def render(self, width: int):
        """Render the current interactive swarm table"""
        bufs = self._visible()

        if bufs:
            self._sel = max(0, min(self._sel, len(bufs) - 1))

        budget, detail = self._layout()
        self._page = max(1, budget - 1)
        view = self._tracker.render_view(
            max(40, width - 2),
            phase=self._phase(),
            selected=self._sel,
            rows_budget=budget,
            detail=detail,
            expanded=self._expanded,
            focus=self._focus,
        )

        if self.shell is not None:
            available = self.shell.overlay_budget()
        else:
            available = _term_rows() - 3

        return Panel(
            view,
            border_style=t(role="muted"),
            padding=(0, 0),
            width=width,
            height=max(3, available),
        )

    def hint(self) -> str:
        """Return key hints for the interactive swarm table"""
        if self._tracker.running:
            tail = ""
        else:
            tail = f" · {tr(key='subagent.finished')}"

        bufs = self._visible()
        can_cancel = bool(
            bufs and bufs[min(self._sel, len(bufs) - 1)].status not in ("done", "error")
        )

        if can_cancel:
            cancel = f" · {tr(key='subagent.cancel_hint')}"
        else:
            cancel = ""

        if _w() < 84:
            return tr(key="subagent.hint_narrow") + cancel + tail

        return tr(key="subagent.hint") + cancel + tail

    def handle_key(self, key: str, event) -> bool:
        """Handle navigation and actions for the swarm overlay"""
        total = len(self._visible())

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "c-x" and total:
            self._visible()[min(self._sel, total - 1)].request_cancel()
        elif key in ("up", "k", "c-p"):
            if self._focus == "phases":
                self._switch_phase(delta=-1)
            elif total:
                self._sel = (self._sel - 1) % total
        elif key in ("down", "j", "c-n"):
            if self._focus == "phases":
                self._switch_phase(delta=1)
            elif total:
                self._sel = (self._sel + 1) % total
        elif key in ("left", "h"):
            self._focus = "phases"
        elif key in ("right", "l"):
            self._focus = "agents"
        elif key == "tab":
            if self._focus == "agents":
                self._focus = "phases"
            else:
                self._focus = "agents"
        elif key == "pageup":
            self._sel = max(0, self._sel - self._page)
        elif key == "pagedown":
            self._sel = min(max(0, total - 1), self._sel + self._page)
        elif key == "home":
            self._sel = 0
        elif key == "end":
            self._sel = max(0, total - 1)
        elif key == "enter":
            if self._focus == "phases":
                self._focus = "agents"
            elif total:
                self._open_selected_agent()

        return True

    def _open_selected_agent(self) -> None:
        """Open the selected subagent in a nested execution-log overlay"""
        if self.shell is None:
            return

        if self._agent_overlay_task is not None and not self._agent_overlay_task.done():
            return

        buffers = self._visible()

        if not buffers:
            return

        selected = buffers[min(self._sel, len(buffers) - 1)]

        try:
            self._agent_overlay_task = asyncio.create_task(
                self._show_selected_agent(buffer=selected),
            )
        except RuntimeError:
            logger.debug(
                "subagent table: no running loop for agent overlay", exc_info=True
            )

    async def _show_selected_agent(self, buffer: SubagentBuffer) -> None:
        """Run the nested execution-log overlay for one selected subagent"""
        if self.shell is None:
            return

        await self.shell.run_overlay(
            overlay=AgentOverlay(tracker=self._tracker, buffer=buffer)
        )

    def _switch_phase(self, delta: int) -> None:
        """Move the phase selection by one signed delta"""
        phases = self._tracker.phase_names()

        if not phases:
            return

        self._phase_idx = (self._phase_idx + delta) % len(phases)
        self._sel = 0
