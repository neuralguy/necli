import asyncio
import itertools
import shutil
import textwrap
import time
from collections.abc import Callable
from contextlib import suppress

from rich import box
from rich.console import Group
from rich.padding import Padding
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.agent.subagent_overlays import TasksOverlay
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer, ToolEvent
from necli.interfaces.cli.ui.agent.subagent_renderer import (
    ExecutionLineCache,
    SubagentRenderer,
    execution_lines,
)
from necli.interfaces.cli.ui.agent.tool_read_model import tool_title_arg
from necli.interfaces.cli.ui.configuration.frame_cache import use_ui_frame_snapshot
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.rows import RowGroup
from necli.interfaces.cli.ui.text_layout import clip_visible, visible_width, wrap_visible


def _w() -> int:
    """Return the configured subagent width capped by terminal width"""
    cap = int(ui_for_render().get(path="subagent.max_width"))
    term = shutil.get_terminal_size((80, 24)).columns

    if cap <= 0:
        return term

    return min(cap, term)


def _one_line(text: str) -> str:
    """Normalize text to one whitespace-collapsed line"""
    return " ".join(text.split())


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


def _full_argument_lines(tool_name: str, arguments: dict) -> list[str]:
    """Format tool arguments without repeating the compact command detail"""
    title_key = "command"

    if tool_name != "shell":
        title_key = tool_title_arg(tool_name=tool_name) or ""

    filtered = {
        key: value
        for key, value in arguments.items()
        if key != title_key
    }

    if not filtered:
        return []

    return _full_value_lines(value=filtered)


def _full_value_lines(value, prefix: str = "") -> list[str]:
    """Format structured tool values without JSON punctuation"""
    if isinstance(value, dict):
        lines: list[str] = []

        for key, item in value.items():
            if isinstance(item, (dict, list)):
                lines.append(f"{prefix}{key}:")
                lines.extend(_full_value_lines(value=item, prefix=f"{prefix}  "))
            else:
                lines.append(f"{prefix}{key}: {item}")

        return lines

    if isinstance(value, list):
        lines: list[str] = []

        for item in value:
            if isinstance(item, (dict, list)):
                lines.extend(_full_value_lines(value=item, prefix=f"{prefix}  "))
            else:
                lines.append(f"{prefix}- {item}")

        return lines

    return [f"{prefix}{value}"]


def _scan_group_line(group: list[ToolEvent], width: int) -> Text:
    """Build one combined row for consecutive finished read and grep calls"""
    names = {ev.tool_name for ev in group}
    read_label = ui_for_render().tool(name="read")["label"]
    grep_label = ui_for_render().tool(name="grep")["label"]

    if names == {"read"}:
        label = read_label
    elif names == {"grep"}:
        label = grep_label
    else:
        label = f"{read_label} + {grep_label}"

    emoji = ui_for_render().tool(name="read")["emoji"]
    paths: list[str] = []

    for ev in group:
        hint = _one_line(text=ev.command)

        if hint and hint not in paths:
            paths.append(hint)

    detail = ", ".join(paths[:3])

    if len(paths) > 3:
        detail += ", …"

    elapsed = sum(ev.elapsed for ev in group)
    elapsed_text = "  " + format_duration(seconds=elapsed, decimal_seconds=True)

    line = Text(f"  {ui_for_render().get(path='subagent.done_emoji')} {emoji} {label}", style=t(role="success"))
    line.append(f" {ui_for_render().get(path='symbols.multiplier')}{len(group)}", style=ui_for_render().get(path="styles.secondary"))

    detail_budget = width - visible_width(s=line.plain) - visible_width(s=elapsed_text) - 2

    if detail and detail_budget >= 4:
        detail_text = Text(detail, style=t(role="dim_text"))
        detail_text.truncate(detail_budget, overflow="ellipsis")
        line.append("  ")
        line.append_text(detail_text)

    line.append(elapsed_text, style=ui_for_render().get(path="styles.secondary"))
    line.truncate(width, overflow="ellipsis")
    return line


def _wrap_preserve(text: str, width: int) -> list[str]:
    """Wrap text while preserving explicit line boundaries"""
    width = max(8, width)
    lines: list[str] = []

    for raw in text.splitlines() or [""]:
        if not raw:
            lines.append("")
        elif raw.isascii() and len(raw) <= width:
            # Most tool output lines are already short. Avoid building a new
            # TextWrapper and running its regexes thousands of times.
            lines.append(raw)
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


class SubagentTracker:
    """Coordinate compact subagent rows, summaries, and interactive overlays"""

    def __init__(
        self,
        buffers: list[SubagentBuffer],
        name: str = "",
        *,
        phased: bool = False,
        session=None,
        save_session: Callable[..., None] | None = None,
        diagnostics: DiagnosticSink | None = None,
    ):
        """Initialize a tracker for one group of subagent buffers"""
        self._buffers = buffers
        self._seq = next(_RUN_SEQ)
        self._name = name.strip() or _derive_run_name(buffers=buffers)
        self._phased = bool(phased)
        self._session = session
        self._save_session = save_session
        self._diagnostics = diagnostics
        self._archived = False
        self._row_keys: list[str] = []
        self._shell = None
        self._running = False
        self._stopped = False
        self._overlay_task: asyncio.Task | None = None
        self._ticker_task: asyncio.Task | None = None
        self._dirty = False
        self._last_inv = 0.0

    def _record_overlay_failure(self, *, event_name: str, error: Exception) -> None:
        """Attribute failed overlay scheduling to this tracker, never another run."""
        if self._diagnostics is not None:
            self._diagnostics.record(
                level="debug", event_name=event_name,
                message="Subagent overlay scheduling failed",
                values={"error": str(error), "error_type": type(error).__name__},
            )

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

    def ordered_buffers(self) -> list[SubagentBuffer]:
        """Group automatic stages around their implementation without changing event indices"""
        ordered = []

        for buffer in self._buffers:
            if buffer.parent_index is not None:
                continue

            children = [worker for worker in self._buffers if worker.parent_index == buffer.index]
            ordered.extend(worker for worker in children if worker.role == "scout")
            ordered.append(buffer)
            ordered.extend(worker for worker in children if worker.role != "scout")

        return ordered

    def add_worker(self, *, buffer: SubagentBuffer) -> None:
        """Show an automatically scheduled worker in the existing run."""
        self._buffers.append(buffer)

        if self._shell is not None:
            buffer.bind_change(self._throttled_invalidate)

            if not self._phased:
                key = f"subagent-{self._seq}-{buffer.index}"
                self._row_keys.append(key)
                before_key = None
                ordered = self.ordered_buffers()

                for following in ordered[ordered.index(buffer) + 1:]:
                    candidate = f"subagent-{self._seq}-{following.index}"

                    if candidate in self._row_keys:
                        before_key = candidate
                        break

                self._shell.attach_rows(
                    key=key, group=RowGroup(
                        label_fn=lambda b=buffer: self.agent_row_label(buffer=b),
                        open_fn=lambda b=buffer: self.open_agent(buffer=b),
                        kind="agent", cancel_fn=lambda b=buffer: b.request_cancel(),
                    ), before_key=before_key,
                )

            self._shell.invalidate()

    def stop(self) -> None:
        """Detach this tracker and print its final compact summary once"""
        if self._stopped:
            return

        self._stopped = True
        self._running = False

        if self._session is not None and not self._archived:
            self._session.add_subagent_run(
                {
                    "name": self._name,
                    "created_at": time.time(),
                    "elapsed": self._total_elapsed(),
                    "buffers": [buffer.to_dict() for buffer in self._buffers],
                }
            )
            self._archived = True

            if self._save_session is None:
                raise RuntimeError("Subagent history persistence is not configured for this session")
            self._save_session(session=self._session)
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
        emoji = str(ui_for_render().get(path="subagent.header_emoji"))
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
            parts.append(f"{ui_for_render().get(path='symbols.error')}{failed}")

        queued = sum(1 for b in self._buffers if b.status == "queued")

        if queued:
            parts.append(tr(key="subagent.queued_n", n=queued))

        line = ui_for_render().get(path="symbols.separator").join(parts)
        limit = max(12, _w() - 4)

        return clip_visible(s=line, width=limit)

    def agent_row_label(self, buffer: SubagentBuffer) -> str:
        """Build one stable row for an independently attached subagent"""
        glyph, _style = SubagentRenderer(buffer=buffer).status_glyph()
        name = buffer.label or tr(key="subagent.short_n", n=buffer.index + 1)
        metrics = (
            f"{SubagentRenderer(buffer=buffer).state_label()}{ui_for_render().get(path='symbols.separator')}"
            f"{SubagentRenderer(buffer=buffer).token_metrics()}"
            f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.calls_n', n=len(buffer.tool_events))}"
            f"{ui_for_render().get(path='symbols.separator')}{self._fmt_clock(secs=buffer.elapsed)}"
        )
        left = f"{glyph} {ui_for_render().get(path='subagent.header_emoji')} {name}"

        if buffer.role:
            left = f"{left}{ui_for_render().get(path='symbols.separator')}{buffer.role}"

        if buffer.model_label:
            left = f"{left}{ui_for_render().get(path='symbols.separator')}{buffer.model_label}"

        budget = max(12, _w() - visible_width(s=metrics) - 7)
        left = _short(text=left, limit=budget)
        return f"{left}  {metrics}"

    def render_summary(self) -> Group:
        """Render the final compact summary printed when tracking stops"""
        done = sum(1 for b in self._buffers if b.status == "done")
        failed = sum(1 for b in self._buffers if b.status == "error")

        if failed:
            glyph = ui_for_render().get(path="subagent.error_emoji")
            style = t(role="error")
        else:
            glyph = ui_for_render().get(path="subagent.done_emoji")
            style = t(role="success")

        header = Text()
        header.append(f"{glyph} {tr(key='subagent.panel_title')}", style=f"{ui_for_render().get(path='styles.strong')} {style}")
        header.append(
            f"{ui_for_render().get(path='symbols.separator')}{self._name}"
            f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.done_n', done=done, total=len(self._buffers))}",
            style=ui_for_render().get(path="styles.secondary")
        )

        if failed:
            header.append(f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.failed_n', n=failed)}", style=t(role="error"))

        header.append(
            f"{ui_for_render().get(path='symbols.separator')}{self._fmt_clock(secs=self._total_elapsed())}",
            style=ui_for_render().get(path="styles.secondary"),
        )
        rows = [header]
        shown = self.ordered_buffers()[:4]

        for buffer in shown:
            row = Text(
                "  " + ui_for_render().get(path="symbols.summary_prefix").rstrip() + " ",
                style=ui_for_render().get(path="styles.secondary"),
            )
            row.append(self.agent_row_label(buffer=buffer), style=t(role="dim_text"))
            rows.append(row)

        if len(self._buffers) > len(shown):
            rows.append(
                Text(
                    f"   {ui_for_render().get(path='symbols.ellipsis')} +{tr(key='subagent.agents_count', n=len(self._buffers) - len(shown))}",
                    style=ui_for_render().get(path="styles.thought"),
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
            self._overlay_task = asyncio.get_running_loop().create_task(self._show_table(sh=sh))
        except RuntimeError as exc:
            self._record_overlay_failure(event_name='ui.subagents.table_schedule_failed', error=exc)

    def open_agent(self, buffer: SubagentBuffer) -> None:
        """Open the interactive execution log for one attached subagent row"""
        sh = self._shell

        if sh is None:
            return

        if self._overlay_task is not None and not self._overlay_task.done():
            return

        try:
            self._overlay_task = asyncio.get_running_loop().create_task(
                self._show_overlay(sh=sh, overlay=AgentOverlay(tracker=self, buffer=buffer)),
            )
        except RuntimeError as exc:
            self._record_overlay_failure(event_name='ui.subagents.agent_schedule_failed', error=exc)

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
            return [b for b in self.ordered_buffers() if b.phase == phase]

        return self.ordered_buffers()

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
        header.append(tr(key="subagent.panel_title"), style=f"{ui_for_render().get(path='styles.strong')} {t(role='magenta')}")

        if self._name:
            header.append(f"{ui_for_render().get(path='symbols.separator')}{self._name}", style=t(role="accent"))

        right = (
            f"{tr(key='subagent.agents_n', done=done, total=total)}{ui_for_render().get(path='symbols.separator')}"
            f"{self._fmt_clock(secs=self._total_elapsed())}"
        )
        gap = width - visible_width(s=header.plain) - visible_width(s=right)
        gap = max(gap, 1)
        header.append(" " * gap)
        header.append(right, style=ui_for_render().get(path="styles.secondary"))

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

        grid = Table.grid(padding=tuple(ui_for_render().get(path="paddings.subagent_grid")))
        grid.add_column()
        grid.add_column()
        grid.add_row(left_panel, right_panel)

        frame = Panel(
            grid,
            box=box.ROUNDED,
            border_style=t(role="accent"),
            padding=tuple(ui_for_render().get(path="paddings.subagent_frame")),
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

        if p_start > 0 and p_end == len(phases):
            phase_lines.append(
                Text(
                    tr(
                        key="subagent.page_range",
                        start=p_start + 1,
                        end=p_end,
                        total=len(phases),
                    ),
                    style=ui_for_render().get(path="styles.secondary"),
                )
            )

        for i in range(p_start, p_end):
            ph = phases[i]
            ph_bufs = self.phase_buffers(phase=ph)
            ph_done = sum(1 for b in ph_bufs if b.status in ("done", "error"))
            is_done = bool(ph_bufs) and ph_done == len(ph_bufs) and ph != active

            if is_done:
                marker = ui_for_render().get(path="subagent.done_emoji") + " "
                mstyle = f"{ui_for_render().get(path='styles.strong')} {t(role='success')}"
                name_style = t(role="success")
            elif ph == active:
                marker = ui_for_render().get(path="symbols.phase_active") + " "
                mstyle = f"{ui_for_render().get(path='styles.strong')} {t(role='accent')}"
                name_style = f"{ui_for_render().get(path='styles.strong')} {t(role='accent')}"
            else:
                marker = "  "
                mstyle = ui_for_render().get(path="styles.secondary")
                name_style = ui_for_render().get(path="styles.secondary")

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
            row.append(count, style=ui_for_render().get(path="styles.secondary"))

            if cursor and ph == shown:
                row.style = Style(bgcolor=t(role="bg_select"))

            phase_lines.append(row)

        if p_end < len(phases):
            phase_lines.append(
                Text(
                    tr(
                        key="subagent.page_range",
                        start=p_start + 1,
                        end=p_end,
                        total=len(phases),
                    ),
                    style=ui_for_render().get(path="styles.secondary"),
                )
            )

        return Panel(
            Group(*phase_lines),
            box=box.ROUNDED,
            title=tr(key="subagent.phases_title"),
            title_align="left",
            border_style=t(role="magenta"),
            padding=tuple(ui_for_render().get(path="paddings.subagent_panel")),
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

        if start > 0 and end == len(shown_bufs):
            agent_lines.append(
                Text(
                    tr(
                        key="subagent.page_range",
                        start=start + 1,
                        end=end,
                        total=len(shown_bufs),
                    ),
                    style=ui_for_render().get(path="styles.secondary"),
                )
            )

        for i in range(start, end):
            row = SubagentRenderer(buffer=shown_bufs[i]).render_agent_row(width=row_w)

            if selected is not None and i == selected:
                row.pad_right(max(0, row_w - visible_width(s=row.plain)))
                row.style = Style(bgcolor=t(role="bg_select"))

            agent_lines.append(row)

        if not agent_lines:
            agent_lines = [Text(tr(key="subagent.no_agents"), style=ui_for_render().get(path="styles.secondary"))]
        elif end < len(shown_bufs):
            agent_lines.append(
                Text(
                    tr(
                        key="subagent.page_range",
                        start=start + 1,
                        end=end,
                        total=len(shown_bufs),
                    ),
                    style=ui_for_render().get(path="styles.secondary"),
                )
            )

        return Panel(
            Group(*agent_lines),
            box=box.ROUNDED,
            title=f"{shown} {shown_done}/{len(shown_bufs)}",
            title_align="left",
            border_style=t(role="accent"),
            padding=tuple(ui_for_render().get(path="paddings.subagent_panel")),
            width=right_w,
        )

    def _detail_panel(self, b: SubagentBuffer, width: int, expanded: bool) -> Panel:
        """Render the optional detailed panel for one selected subagent"""
        pad = tuple(ui_for_render().get(path="paddings.subagent_panel"))

        _, right_pad, _, left_pad = Padding.unpack(pad=pad)

        # Available detail-panel content width in terminal cells
        inner = max(20, width - 4 - right_pad - left_pad)
        lines: list[Text] = SubagentRenderer(buffer=b).render_block(width=inner, wrap_words=_wrap_words)

        if expanded:
            lines.extend(_detail_tail(b=b, inner=inner))

        if b.status == "error":
            border = t(role="error")
        elif b.status == "done":
            border = t(role="success")
        else:
            border = t(role="magenta")

        return Panel(Group(*lines), box=box.ROUNDED, border_style=border, padding=pad, width=width)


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
        return [Text(f"  {ln[: inner - 2]}", style=ui_for_render().get(path="styles.secondary")) for ln in body[-limit:]]

    out: list[Text] = []

    for ev in b.tool_events[-limit:]:
        if ev.status == "done":
            mark, style = ui_for_render().get(path="subagent.done_emoji"), t(role="success")
        elif ev.status == "error":
            mark, style = ui_for_render().get(path="subagent.error_emoji"), t(role="error")
        else:
            mark, style = ui_for_render().get(path="symbols.pending"), ui_for_render().get(path="styles.secondary")

        if ev.command:
            cmd = f" {ev.command.strip()}"
        else:
            cmd = ""

        out.append(Text(f"  {mark}{ev.emoji} {ev.tool_name}{cmd}"[:inner], style=style))

    return out or [Text(f"  {tr(key='subagent.no_output')}", style=ui_for_render().get(path="styles.secondary"))]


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
        self._log_cache = ExecutionLineCache()

    def version(self):
        """Return the render version used by overlay invalidation"""
        if self._tracker.running and self._buffer.status not in ("done", "error"):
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
        lines = self._log_cache.render(buffer=self._buffer, width=inner, full=False, wrap_text=_wrap_preserve, scan_group=_scan_group_line, argument_lines=_full_argument_lines)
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

        glyph, _style = SubagentRenderer(buffer=self._buffer).status_glyph()
        name = self._buffer.label or tr(key="subagent.short_n", n=self._buffer.index + 1)
        title = f" {glyph} {ui_for_render().get(path='subagent.header_emoji')} {name}"

        if self._buffer.role:
            title = f"{title}{ui_for_render().get(path='symbols.separator')}{self._buffer.role}"

        if self._buffer.model_label:
            title = f"{title}{ui_for_render().get(path='symbols.separator')}{self._buffer.model_label}"

        title = f"{clip_visible(s=title, width=max(8, width - 2))} "
        metrics = clip_visible(
            s=(
                f"{SubagentRenderer(buffer=self._buffer).token_metrics()}"
                f"{ui_for_render().get(path='symbols.separator')}"
                f"{tr(key='subagent.calls_n', n=len(self._buffer.tool_events))}"
                f"{ui_for_render().get(path='symbols.separator')}"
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
            box=getattr(box, ui_for_render().get(path="borders.subagent")),
            title=title,
            title_align="left",
            subtitle=f" {metrics} ",
            subtitle_align="right",
            border_style=border,
            padding=tuple(ui_for_render().get(path="paddings.subagent_panel")),
            width=width,
            height=max(3, budget),
        )

    def hint(self) -> str:
        """Return the key-hint text for the agent overlay"""
        separator = ui_for_render().get(path="symbols.separator")
        hint = separator.join(
            tr(key=key)
            for key in (
                "subagent.hint_scroll", "subagent.hint_page",
                "subagent.hint_follow", "subagent.hint_back",
            )
        )

        if self._buffer.status not in ("done", "error"):
            hint += f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.cancel_hint')}"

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


async def tasks_interactive(session) -> None:
    """Open the full-screen archived subagent task viewer"""
    shell = get_shell()

    if shell is None:
        return

    await shell.run_overlay(overlay=TasksOverlay(session=session, render_execution=lambda *, buffer, width, full: execution_lines(buffer=buffer, width=width, full=full, wrap_text=_wrap_preserve, scan_group=_scan_group_line, argument_lines=_full_argument_lines)))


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
        """Render the swarm table with per-frame appearance lookups."""
        with use_ui_frame_snapshot():
            return self._render_view(width=width)

    def _render_view(self, width: int):
        """Build the panel after binding one disposable settings snapshot."""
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
            box=getattr(box, ui_for_render().get(path="borders.subagent")),
            border_style=t(role="muted"),
            padding=tuple(ui_for_render().get(path="paddings.subagent_frame")),
            width=width,
            height=max(3, available),
        )

    def hint(self) -> str:
        """Return key hints for the interactive swarm table"""
        if self._tracker.running:
            tail = ""
        else:
            tail = f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.finished')}"

        bufs = self._visible()
        can_cancel = bool(
            self._focus == "agents"
            and bufs
            and bufs[min(self._sel, len(bufs) - 1)].status not in ("done", "error")
        )

        if can_cancel:
            cancel = f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.cancel_hint')}"
        else:
            cancel = ""

        keys = ["subagent.hint_column", "subagent.hint_move"]

        if _w() >= 84:
            keys.extend(("subagent.hint_page", "subagent.hint_details"))

        keys.append("subagent.hint_back")
        return ui_for_render().get(path="symbols.separator").join(tr(key=key) for key in keys) + cancel + tail

    def handle_key(self, key: str, event) -> bool:
        """Handle navigation and actions for the swarm overlay"""
        total = len(self._visible())

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "c-x" and self._focus == "agents" and total:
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
            self._agent_overlay_task = asyncio.get_running_loop().create_task(
                self._show_selected_agent(buffer=selected),
            )
        except RuntimeError as exc:
            self._tracker._record_overlay_failure(event_name='ui.subagents.nested_agent_schedule_failed', error=exc)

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
