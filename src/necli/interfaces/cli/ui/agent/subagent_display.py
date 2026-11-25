from __future__ import annotations

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.text_layout import clip_visible

console = Console()


def _w() -> int:
    """Return the configured subagent panel width capped by terminal width"""
    cap = int(ui_for_render().get(path="subagent.max_width"))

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
    mode_icon = ui_for_render().get(path="subagent.header_emoji")
    short_prompt = clip_visible(s=prompt, width=ui_for_render().get(path="limits.tool_argument_width"))

    text = Text()
    text.append(f"  {mode_icon} ", style=f"{ui_for_render().get(path='styles.strong')} {t(role='subagent')}")
    text.append(f"Subagent {index + 1}/{total}", style=f"{ui_for_render().get(path='styles.strong')} {t(role='subagent')}")

    if model_label:
        text.append(
            f"{ui_for_render().get(path='symbols.separator')}{model_label}",
            style=ui_for_render().get(path="styles.secondary"),
        )

    text.append(f"\n  {short_prompt}", style=ui_for_render().get(path="styles.secondary"))
    pad = tuple(ui_for_render().get(path="paddings.subagent_panel"))
    console.print(
        Panel(text, box=getattr(box, ui_for_render().get(path="borders.subagent")), border_style=t(role="subagent"), padding=pad, width=_w()),
    )


def show_subagent_status(index: int, message: str):
    """Render one subagent status line"""
    icon = ui_for_render().get(path="subagent.header_emoji")
    console.print(
        Text(f"  {icon} Subagent {index + 1}: {message}", style=f"{ui_for_render().get(path='styles.secondary')} {t(role='subagent')}"),
    )


def show_subagent_done(index: int, result=None):
    """Render one completed subagent result panel"""
    if result is None:
        return

    pad = tuple(ui_for_render().get(path="paddings.subagent_panel"))
    err_emoji = ui_for_render().get(path="subagent.error_emoji")
    done_emoji = ui_for_render().get(path="subagent.done_emoji")

    if result.error:
        text = Text()
        text.append(f"  {err_emoji} Subagent {index + 1} ", style=f"{ui_for_render().get(path='styles.strong')} {t(role='error')}")
        text.append("FAILED: " + clip_visible(s=result.error, width=ui_for_render().get(path="limits.subagent_response_width")), style=t(role="error"))
        console.print(Panel(text, box=getattr(box, ui_for_render().get(path="borders.subagent")), border_style=t(role="error"), padding=pad, width=_w()))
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
            f"  {done_emoji} Subagent {index + 1} ", style=f"{ui_for_render().get(path='styles.strong')} {t(role='success')}"
        )
        model_label = getattr(result, "model_label", "")

        if model_label:
            text.append(
                f"{ui_for_render().get(path='symbols.separator')}{model_label}",
                style=ui_for_render().get(path="styles.secondary"),
            )

        if stats:
            text.append(f" ({stats})", style=ui_for_render().get(path="styles.secondary"))

        response_preview = clip_visible(s=result.response, width=ui_for_render().get(path="limits.subagent_response_width"))

        text.append(f"\n  {response_preview}", style="")
        console.print(
            Panel(text, box=getattr(box, ui_for_render().get(path="borders.subagent")), border_style=t(role="success"), padding=pad, width=_w()),
        )
