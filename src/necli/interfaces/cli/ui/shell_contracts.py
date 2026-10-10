from __future__ import annotations

from typing import Protocol, runtime_checkable

from prompt_toolkit.buffer import Buffer


@runtime_checkable
class ShellBufferHost(Protocol):
    """Only the editing buffers and redraw request exposed to UI primitives."""

    input_buffer: Buffer
    overlay_buffer: Buffer

    def invalidate(self) -> None:
        """Request repaint after an overlay updates its text."""
