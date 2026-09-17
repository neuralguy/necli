"""Display one live background-task indicator in the shell dynamic zone

Classes:
    TaskIndicator - Tracks one task label, status, elapsed time, and redraw ticker
        __init__ - Initializes one task indicator
        start - Starts rendering and the elapsed-time ticker
        update - Updates status text and ensures the ticker is running
        finish - Stops the ticker and removes the dynamic row
        _tick - Refreshes elapsed time once per second
        _render - Renders the current task state into the shell dynamic zone
"""

from __future__ import annotations

import asyncio
import time

from rich.text import Text

from ui.shell import get_shell


class TaskIndicator:
    """Track one task label, status, elapsed time, and redraw ticker"""

    def __init__(self, key: str, title: str) -> None:
        """Initialize one task indicator"""
        self.key = key
        self.title = title
        self.status = ""
        self._t0 = time.monotonic()
        self._ticker: asyncio.Task | None = None

    def start(self) -> None:
        """Start rendering and the elapsed-time ticker"""
        self._render()

        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.create_task(self._tick(), name=f"indicator-{self.key}")

    def update(self, status: str = "") -> None:
        """Update status text and ensure the ticker is running"""

        if self._ticker is None or self._ticker.done():
            self.start()

        if status:
            self.status = status

        self._render()

    def finish(self) -> None:
        """Stop the ticker and remove the dynamic row"""

        if self._ticker is not None and not self._ticker.done():
            self._ticker.cancel()

        self._ticker = None
        shell = get_shell()

        if shell is not None:
            shell.clear_dynamic(key=self.key)

    async def _tick(self) -> None:
        """Refresh elapsed time once per second"""

        try:
            while True:
                await asyncio.sleep(1)
                self._render()
        except asyncio.CancelledError:
            return

    def _render(self) -> None:
        """Render the current task state into the shell dynamic zone"""
        elapsed = max(0, int(time.monotonic() - self._t0))
        parts = [self.title]

        if self.status:
            parts.append(self.status)

        parts.append(f"{elapsed}s")
        line = Text("⚙︎ " + " · ".join(parts), style="dim")
        shell = get_shell()

        if shell is not None:
            shell.set_dynamic(key=self.key, renderable=line)
