from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from necli.application.agent.subagents.control import SubagentControl
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import ExecutionLineCache
from necli.interfaces.cli.ui.agent.subagent_view import (
    _full_argument_lines,
    _scan_group_line,
    _wrap_preserve,
)
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.text_layout import clip_visible


class MentorView:
    """Own reviewer buffers, row status, and overlay opening"""

    def __init__(self, text: str, model_label: str, *, shell, control_factory: Callable[[], SubagentControl]) -> None:
        """Initialize one persistent mentor view"""
        self.text = text
        self.model_label = model_label
        self._shell = shell
        self._control_factory = control_factory
        self.buffers: list[SubagentBuffer] = []
        self.status = "idle"
        self._overlay_task: asyncio.Task | None = None

    def begin_review(self) -> SubagentBuffer:
        """Add and start one mentor review activity buffer"""
        buffer = SubagentBuffer(
            index=len(self.buffers),
            prompt=self.text,
            model_label=self.model_label,
            phase="Mentor",
            label=tr(key="mentor.review_n", n=len(self.buffers) + 1),
            role="mentor",
            control=self._control_factory(),
        )
        buffer.bind_change(self._invalidate)
        buffer.on_start()
        self.buffers.append(buffer)
        self.status = "checking"
        self._sync_shell()
        return buffer

    def set_verdict(self, verdict: str) -> None:
        """Apply the latest mentor verdict to the mentor row"""
        if verdict == "PASS":
            self.status = "pass"
        else:
            self.status = "fail"

        self._sync_shell()

    def set_error(self, error: str) -> None:
        """Record mentor failure and mark the mentor row failed"""
        if self.buffers and self.buffers[-1].status not in ("done", "error"):
            self.buffers[-1].on_error(error=error)

        self.status = "fail"
        self._sync_shell()

    def set_task(self, text: str) -> None:
        """Update the current task text shown in the overlay title"""
        self.text = text
        self._sync_shell()

    def open(self) -> None:
        """Open the review history overlay"""
        shell = self._shell

        if shell is None:
            return

        if self._overlay_task is not None and not self._overlay_task.done():
            return

        self._overlay_task = asyncio.create_task(
            shell.run_overlay(overlay=MentorOverlay(view=self)),
            name="mentor-overlay",
        )

    def _invalidate(self) -> None:
        """Refresh the active shell after review activity changes"""
        shell = self._shell

        if shell is not None:
            shell.invalidate()

    def _sync_shell(self) -> None:
        """Synchronize mentor row text, action, and status with the shell"""
        shell = self._shell

        if shell is not None:
            shell.set_mentor(text=self.text, open_fn=self.open, status=self.status)


class MentorOverlay(Overlay):
    """Render review activity and reports with subagent-style navigation"""

    expand_height = True
    restore_input_to_bottom = True

    def __init__(self, view: MentorView) -> None:
        """Initialize review history navigation"""
        super().__init__()
        self._view = view
        self._offset = 0
        self._page = 1
        self._follow = True
        self._total = 0
        self._log_caches: dict[SubagentBuffer, ExecutionLineCache] = {}

    def version(self):
        """Return the state used for overlay invalidation"""
        revisions = tuple(buffer.revision for buffer in self._view.buffers)
        active = self._view.status == "checking" and any(
            buffer.status not in ("done", "error") for buffer in self._view.buffers
        )
        tick = int(time.monotonic() * 2) if active else 0
        return revisions, self._offset, self._follow, tick

    def render(self, width: int):
        """Render the paged review activity history"""
        if self.shell is not None:
            budget = self.shell.overlay_budget()
        else:
            budget = 10

        inner = max(20, width - 6)
        lines: list[Text] = []
        active = set(self._view.buffers)
        for obsolete in set(self._log_caches) - active:
            del self._log_caches[obsolete]

        for index, buffer in enumerate(self._view.buffers):
            if index:
                lines.append(Text(""))

            lines.append(
                Text(
                    tr(key="mentor.review_n", n=index + 1),
                    style=f"{ui_for_render().get(path='styles.strong')} {t(role='magenta')}",
                )
            )
            cache = self._log_caches.get(buffer)
            if cache is None:
                cache = self._log_caches[buffer] = ExecutionLineCache()
            lines.extend(cache.render(buffer=buffer, width=inner, full=False, wrap_text=_wrap_preserve, scan_group=_scan_group_line, argument_lines=_full_argument_lines))

        if not lines:
            lines.append(Text(f"  {tr(key='mentor.no_reviews')}", style=ui_for_render().get(path="styles.secondary")))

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

        title = clip_visible(
            s=(
                f" {ui_for_render().get(path='symbols.mentor')} {self._view.text}"
                f"{ui_for_render().get(path='symbols.separator')}{self._view.model_label}"
            ),
            width=max(8, width - 2),
        )

        if self._view.status == "checking":
            border = t(role="warning")
        elif self._view.status == "fail":
            border = t(role="error")
        else:
            border = t(role="magenta")

        return Panel(
            renderable=Group(*visible),
            box=getattr(box, ui_for_render().get(path="borders.notice")),
            title=f"{title} ",
            title_align="left",
            border_style=border,
            padding=tuple(ui_for_render().get(path="paddings.notice")),
            width=width,
            height=max(3, budget),
        )

    def hint(self) -> str:
        """Return overlay navigation help"""
        return ui_for_render().get(path="symbols.separator").join(
            tr(key=key)
            for key in ("mentor.hint_scroll", "mentor.hint_page", "mentor.hint_close")
        )

    def handle_key(self, key: str, event) -> bool:
        """Handle overlay navigation and closing"""
        del event

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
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
