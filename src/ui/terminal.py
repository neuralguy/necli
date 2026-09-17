"""Detect terminal dimensions and color capabilities for the interactive UI

Functions:
    term_size - Returns terminal columns and rows with a non-terminal fallback
    detect_color_depth - Selects prompt-toolkit color depth from terminal environment variables
    color_system_for - Maps prompt-toolkit color depth to the matching Rich color system
"""

from __future__ import annotations

import os

from prompt_toolkit.output import ColorDepth


def term_size() -> tuple[int, int]:
    """Return terminal columns and rows with a non-terminal fallback"""

    try:
        sz = os.get_terminal_size()
        return sz.columns, sz.lines
    except OSError:
        return 80, 24


def detect_color_depth() -> ColorDepth:
    """Select prompt-toolkit color depth from terminal environment variables"""

    if os.environ.get("UI_COLOR_DEPTH"):
        name = os.environ["UI_COLOR_DEPTH"].strip().lower()
        table = {
            "1": ColorDepth.DEPTH_1_BIT,
            "mono": ColorDepth.DEPTH_1_BIT,
            "4": ColorDepth.DEPTH_4_BIT,
            "16": ColorDepth.DEPTH_4_BIT,
            "8": ColorDepth.DEPTH_8_BIT,
            "256": ColorDepth.DEPTH_8_BIT,
            "24": ColorDepth.DEPTH_24_BIT,
            "truecolor": ColorDepth.DEPTH_24_BIT,
        }

        if name in table:
            return table[name]

    colorterm = os.environ.get("COLORTERM", "").lower()

    if colorterm in ("truecolor", "24bit"):
        return ColorDepth.DEPTH_24_BIT

    term = os.environ.get("TERM", "").lower()

    if "256" in term or "direct" in term:
        return ColorDepth.DEPTH_8_BIT

    if not term or term == "dumb":
        return ColorDepth.DEPTH_1_BIT

    return ColorDepth.DEPTH_4_BIT


def color_system_for(depth: ColorDepth) -> str:
    """Map prompt-toolkit color depth to the matching Rich color system"""
    return {
        ColorDepth.DEPTH_1_BIT: "standard",
        ColorDepth.DEPTH_4_BIT: "standard",
        ColorDepth.DEPTH_8_BIT: "256",
        ColorDepth.DEPTH_24_BIT: "truecolor",
    }[depth]
