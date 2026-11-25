from __future__ import annotations

import asyncio
import time

from typing import TYPE_CHECKING

from rich.text import Text

from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


class TaskIndicator:
    """Track one task label, status, elapsed time, and redraw ticker"""

    def __init__(self, key: str, title: str, *, shell: Shell, ui: UiDependencies) -> None:
        """Initialize one task indicator"""
        self.shell = shell
        self.ui = ui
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
        self.shell.clear_dynamic(key=self.key)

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
        line = Text(self.ui.settings.get(key="activity_icons.working") + " " + self.ui.settings.get(key="symbols.separator").join(parts), style=self.ui.settings.get(key="styles.secondary"))
        self.shell.set_dynamic(key=self.key, renderable=line)
