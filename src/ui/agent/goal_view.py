"""Show persistent goal evaluation activity and reports in an interactive overlay

Classes:
    GoalView - Owns evaluator buffers, row status, and overlay opening
        __init__ - Initializes one persistent goal view
        begin_evaluation - Adds and starts one evaluator activity buffer
        set_verdict - Applies the latest evaluator verdict to the goal row
        set_error - Records evaluator failure and marks the goal row failed
        open - Opens the evaluator history overlay
        _invalidate - Refreshes the shell after evaluator activity changes
        _sync_shell - Synchronizes goal row state with the shell
    GoalOverlay - Renders evaluator actions and reports with subagent-style navigation
        __init__ - Initializes evaluator history navigation
        version - Returns the state used for overlay invalidation
        render - Renders the paged evaluator activity history
        hint - Returns overlay navigation help
        handle_key - Handles overlay navigation and closing
"""

from __future__ import annotations

import asyncio
import time

from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from config.i18n import t as tr
from config.themes import t
from ui.agent.subagent_view import SubagentBuffer
from ui.overlay import Overlay
from ui.shell import get_shell
from ui.text_layout import clip_visible


class GoalView:
    """Own evaluator buffers, row status, and overlay opening"""

    def __init__(self, text: str, model_label: str) -> None:
        """Initialize one persistent goal view"""
        self.text = text
        self.model_label = model_label
        self.buffers: list[SubagentBuffer] = []
        self.status = "idle"
        self._overlay_task: asyncio.Task | None = None

    def begin_evaluation(self) -> SubagentBuffer:
        """Add and start one evaluator activity buffer"""
        buffer = SubagentBuffer(
            index=len(self.buffers),
            prompt=self.text,
            model_label=self.model_label,
            phase="Goal",
            label=f"Review {len(self.buffers) + 1}",
            role="verifier",
        )
        buffer.bind_change(self._invalidate)
        buffer.on_start()
        self.buffers.append(buffer)
        self.status = "checking"
        self._sync_shell()
        return buffer

    def set_verdict(self, verdict: str) -> None:
        """Apply the latest evaluator verdict to the goal row"""
        if verdict == "PASS":
            self.status = "idle"
        else:
            self.status = "fail"

        self._sync_shell()

    def set_error(self, error: str) -> None:
        """Record evaluator failure and mark the goal row failed"""
        if self.buffers and self.buffers[-1].status not in ("done", "error"):
            self.buffers[-1].on_error(error=error)

        self.status = "fail"
        self._sync_shell()

    def open(self) -> None:
        """Open the evaluator history overlay"""
        shell = get_shell()

        if shell is None:
            return

        if self._overlay_task is not None and not self._overlay_task.done():
            return

        self._overlay_task = asyncio.create_task(
            shell.run_overlay(overlay=GoalOverlay(view=self)),
            name="goal-overlay",
        )

    def _invalidate(self) -> None:
        """Refresh the active shell after evaluator activity changes"""
        shell = get_shell()

        if shell is not None:
            shell.invalidate()

    def _sync_shell(self) -> None:
        """Synchronize goal row text, action, and status with the shell"""
        shell = get_shell()

        if shell is not None:
            shell.set_goal(text=self.text, open_fn=self.open, status=self.status)


class GoalOverlay(Overlay):
    """Render evaluator actions and reports with subagent-style navigation"""

    expand_height = True
    restore_input_to_bottom = True

    def __init__(self, view: GoalView) -> None:
        """Initialize evaluator history navigation"""
        super().__init__()
        self._view = view
        self._offset = 0
        self._page = 1
        self._follow = True
        self._total = 0

    def version(self):
        """Return the state used for overlay invalidation"""
        revisions = tuple(buffer.revision for buffer in self._view.buffers)
        tick = int(time.monotonic() * 2)
        return revisions, self._offset, self._follow, tick

    def render(self, width: int):
        """Render the paged evaluator activity history"""
        if self.shell is not None:
            budget = self.shell.overlay_budget()
        else:
            budget = 10

        inner = max(20, width - 6)
        lines: list[Text] = []

        for index, buffer in enumerate(self._view.buffers):
            if index:
                lines.append(Text(""))

            lines.append(
                Text(
                    f"Review {index + 1}",
                    style=f"bold {t(role='magenta')}",
                )
            )
            lines.extend(buffer.execution_lines(width=inner))

        if not lines:
            lines.append(Text(f"  {tr(key='goal.no_evaluations')}", style="dim"))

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
            s=f" 🎯 {self._view.text} · {self._view.model_label}",
            width=max(8, width - 2),
        )

        if self._view.status == "checking":
            border = t(role="warning")
        elif self._view.status == "fail":
            border = t(role="error")
        else:
            border = t(role="magenta")

        return Panel(
            Group(*visible),
            title=f"{title} ",
            title_align="left",
            border_style=border,
            padding=(0, 1),
            width=width,
            height=max(3, budget),
        )

    def hint(self) -> str:
        """Return overlay navigation help"""
        return tr(key="goal.overlay_hint")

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
