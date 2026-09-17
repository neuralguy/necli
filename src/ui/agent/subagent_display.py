"""Render subagent start, status, and completion panels

Objects:
    console - Writes standalone subagent panels to the terminal

Functions:
    _w - Returns the configured subagent panel width capped by terminal width
    show_subagent_start - Renders one subagent start panel
    show_subagent_status - Renders one subagent status line
    show_subagent_done - Renders one completed subagent result panel
"""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from config.i18n import format_duration
from config.themes import t
from config.ui import ui

console = Console()


def _w() -> int:
    """Return the configured subagent panel width capped by terminal width"""
    cap = int(ui.get("subagent.max_width", 0))

    if cap <= 0:
        return console.width

    return min(cap, console.width)


def show_subagent_start(
    index: int,
    total: int,
    prompt: str,
    model_label: str = "",
):
    """Render one subagent start panel"""
    mode_icon = ui.get("subagent.header_emoji", "◉")
    short_prompt = prompt[:120]

    if len(prompt) > 120:
        short_prompt += "…"

    text = Text()
    text.append(f"  {mode_icon} ", style=f"bold {t(role='magenta')}")
    text.append(f"Subagent {index + 1}/{total}", style=f"bold {t(role='magenta')}")

    if model_label:
        text.append(f" · {model_label}", style="dim")

    text.append(f"\n  {short_prompt}", style="dim")
    pad = tuple(ui.get("paddings.subagent_panel", [0, 1]))
    console.print(
        Panel(text, border_style=t(role="magenta"), padding=pad, width=_w()),
    )


def show_subagent_status(index: int, message: str):
    """Render one subagent status line"""
    icon = ui.get("subagent.header_emoji", "◉")
    console.print(
        f"  [dim {t(role='magenta')}]{icon} Subagent {index + 1}: {message}[/dim {t(role='magenta')}]",
    )


def show_subagent_done(index: int, result=None):
    """Render one completed subagent result panel"""
    if result is None:
        return

    pad = tuple(ui.get("paddings.subagent_panel", [0, 1]))
    err_emoji = ui.get("subagent.error_emoji", "×")
    done_emoji = ui.get("subagent.done_emoji", "\u2713")

    if result.error:
        text = Text()
        text.append(f"  {err_emoji} Subagent {index + 1} ", style=f"bold {t(role='error')}")
        text.append(f"FAILED: {result.error[:200]}", style=t(role="error"))
        console.print(Panel(text, border_style=t(role="error"), padding=pad, width=_w()))
    else:
        elapsed = ""

        if result.elapsed:
            elapsed = format_duration(seconds=result.elapsed, decimal_seconds=True)

        iters = ""

        if result.iterations:
            iters = f"{result.iterations} iter"

        stats = ", ".join(filter(None, [iters, elapsed]))
        text = Text()
        text.append(
            f"  {done_emoji} Subagent {index + 1} ", style=f"bold {t(role='success')}"
        )
        model_label = getattr(result, "model_label", "")

        if model_label:
            text.append(f" · {model_label}", style="dim")

        if stats:
            text.append(f" ({stats})", style="dim")

        response_preview = result.response[:200]

        if len(result.response) > 200:
            response_preview += "…"

        text.append(f"\n  {response_preview}", style="")
        console.print(
            Panel(text, border_style=t(role="success"), padding=pad, width=_w()),
        )
