from __future__ import annotations

import io
import re
from typing import Any

from rich.console import Console


class RichBridge:
    """Convert Rich renderables into ANSI text for prompt-toolkit windows"""

    def __init__(self, color_system: str = "truecolor") -> None:
        """Initialize the instance-owned console used for conversions"""
        self.color_system = color_system
        self._console = Console(
            file=io.StringIO(),
            force_terminal=True,
            color_system=color_system,
            soft_wrap=False,
            legacy_windows=False,
            highlight=False,
        )

    def to_ansi(self, renderable: Any, width: int) -> str:
        """Convert one renderable to ANSI text at a requested width"""

        if isinstance(renderable, str):
            return renderable

        self._console.width = max(8, width)

        with self._console.capture() as capture:
            self._console.print(renderable, end="")

        return capture.get()


def ansi_rows(s: str) -> int:
    """Count terminal rows in an ANSI string"""
    s = s.rstrip("\n")

    if not s:
        return 0

    return s.count("\n") + 1


# Match a CSI Select Graphic Rendition sequence: ESC, '[', digits and semicolons, then 'm'
_SGR_RE = re.compile(pattern=r"\x1b\[[0-9;]*m")


def _carry_sgr(text: str) -> str:
    """Return the graphic state left open at the end of the clipped-off rows"""
    active: list[str] = []

    for sequence in _SGR_RE.findall(text):
        params = sequence[2:-1]

        if params in ("", "0") or params.startswith("0;"):
            active = []
        else:
            active.append(sequence)

    return "".join(active)


def clip_ansi_tail(s: str, keep_rows: int) -> tuple[str, int]:
    """Keep the last terminal rows of an ANSI block and count the dropped rows"""
    rows = s.rstrip("\n").split("\n")

    if len(rows) <= keep_rows:
        return s, 0

    dropped = rows[: len(rows) - keep_rows]
    tail = "\n".join(rows[len(rows) - keep_rows :])
    carried = _carry_sgr(text="\n".join(dropped))

    if carried:
        tail = carried + tail

    return tail, len(dropped)


def _renderable_ends_blank(renderable: Any) -> bool:
    """Report whether a Rich renderable ends with a blank row"""

    if isinstance(renderable, str):
        return not renderable.strip()

    plain = getattr(renderable, "plain", None)

    if isinstance(plain, str):
        return not plain.strip()

    parts = getattr(renderable, "renderables", None)

    if parts:
        return _renderable_ends_blank(renderable=parts[-1])

    return False


def _raw_ends_blank(text: str) -> bool:
    """Report whether raw terminal text ends with a blank row"""

    if not text.endswith("\n"):
        return False

    return not text[:-1].rsplit("\n", 1)[-1].strip()
