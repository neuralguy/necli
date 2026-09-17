"""Represent interactive rows shown below the terminal prompt

Classes:
    RowGroup - Couples a dynamic row label with the action opened from that row
        __init__ - Stores row callbacks and display metadata
        label - Returns the current row label
        open - Opens the row target
        cancel - Cancels the row target when cancellation is available
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ui.shell import Shell


class RowGroup:
    """Couple a dynamic lower-row label with the action opened from that row"""

    def __init__(
        self,
        label_fn: Callable[[], str],
        open_fn: Callable[[], None],
        *,
        kind: str = "agent",
        summary_count: int = 1,
        animated: bool = False,
        cancel_fn: Callable[[], bool] | None = None,
    ) -> None:
        """Store row callbacks and display metadata"""
        self._label_fn = label_fn
        self._open_fn = open_fn
        self.kind = kind
        self.summary_count = max(1, summary_count)
        self.animated = animated
        self._cancel_fn = cancel_fn
        self.shell: Shell | None = None

    def label(self) -> str:
        """Return the current row label"""
        return self._label_fn()

    def open(self) -> None:
        """Open the row target"""
        self._open_fn()

    def cancel(self) -> bool:
        """Cancel the row target when cancellation is available"""

        if self._cancel_fn is None:
            return False

        return self._cancel_fn()
