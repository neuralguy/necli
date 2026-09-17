"""Convert Rich renderables to terminal strings and inspect their layout

Classes:
    RichBridge - Converts Rich renderables into ANSI text for prompt-toolkit windows
        __init__ - Stores the Rich color system used for conversions
        to_ansi - Converts one renderable to ANSI text at a requested width

Functions:
    ansi_rows - Counts terminal rows in an ANSI string
    _renderable_ends_blank - Reports whether a Rich renderable ends with a blank row
    _raw_ends_blank - Reports whether raw terminal text ends with a blank row
"""

from __future__ import annotations

import io
from typing import Any

from rich.console import Console


class RichBridge:
    """Convert Rich renderables into ANSI text for prompt-toolkit windows"""

    def __init__(self, color_system: str = "truecolor") -> None:
        """Store the Rich color system used for conversions"""
        self.color_system = color_system

    def to_ansi(self, renderable: Any, width: int) -> str:
        """Convert one renderable to ANSI text at a requested width"""

        if isinstance(renderable, str):
            return renderable

        buf = io.StringIO()
        con = Console(
            file=buf,
            width=max(8, width),
            force_terminal=True,
            color_system=self.color_system,
            soft_wrap=False,
            legacy_windows=False,
            highlight=False,
        )

        con.print(renderable, end="")
        return buf.getvalue()


def ansi_rows(s: str) -> int:
    """Count terminal rows in an ANSI string"""
    s = s.rstrip("\n")

    if not s:
        return 0

    return s.count("\n") + 1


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
