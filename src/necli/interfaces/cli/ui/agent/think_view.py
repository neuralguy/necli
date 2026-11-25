import os
import re

from rich.cells import cell_len, chop_cells
from rich.console import Group
from rich.text import Text

from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as _i18n
from necli.interfaces.cli.ui.configuration.themes import t as _theme
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.text_styles import inline_markdown_text, styled_count_text

# Matches Markdown heading, quote, list, ordered-list, and horizontal-rule prefixes
_MD_LINE_PREFIX_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+|[-*_]{3,}\s*$)"
)
# Matches complete backtick or tilde Markdown code fence delimiter lines
_MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})[^\n]*$")


def _collapsed_thought_source(text: str) -> str:
    """Flatten Markdown blocks while preserving inline emphasis for compact UI"""
    lines: list[str] = []

    for line in text.splitlines():
        if _MD_FENCE_RE.match(line):
            continue

        # Matches Markdown task-list markers with an unchecked or checked box
        line = re.sub(r"^\s*[-*+]\s+\[[ xX]\]\s+", "", line)
        line = _MD_LINE_PREFIX_RE.sub("", line)

        if line.strip():
            lines.append(line.strip())

    return " ".join(" ".join(lines).split())


def collapsed_thought_text(text: str, *, base_style: str) -> Text:
    """Build styled Rich text for a collapsed thought"""
    return inline_markdown_text(
        _collapsed_thought_source(text),
        base_style=base_style,
        code_style=_theme(role="info"),
    )


def append_expand_hint(target: Text, hint: str, *, base_style: str) -> None:
    """Append an expand hint with its hidden-line count highlighted"""
    # Matches the decimal line count embedded in a localized expand hint
    match = re.search(r"\d+", hint)

    if match is None:
        target.append(hint, style=base_style)
        return

    target.append_text(
        styled_count_text(
            hint,
            int(match.group(0)),
            base_style=base_style,
            number_style=f"{ui_for_render().get(path='styles.strong')} {_theme(role='info')}",
        )
    )


def _wrapped_lines(text: str, width: int) -> int:
    """Count terminal-wrapped lines for text at a specified width"""
    total = 0

    for line in text.splitlines() or [""]:
        total += max(1, (len(line) + width - 1) // width)

    return total


def compact_thought_preview(
    text: str,
    prefix: str,
    terminal_width: int,
    available: int,
) -> tuple[str, str | None]:
    """Fit a collapsed thought and expand hint into one terminal row"""
    payload_width = max(0, terminal_width - 5 - cell_len("   " + prefix))

    if cell_len(text) <= payload_width:
        return text, None

    lines = _wrapped_lines(text=text, width=available)
    suffix = _i18n(key="compact.reasoning_expand", n=lines)
    preview_width = max(0, payload_width - cell_len(" " + suffix))

    if preview_width:
        preview = chop_cells(text, preview_width)[0]
    else:
        preview = ""

    if cell_len(suffix) > payload_width:
        if payload_width:
            suffix = chop_cells(suffix, payload_width)[0]
        else:
            suffix = ""

        preview = ""

    return preview, suffix


def render_thinking_summary(
    text: str,
    *,
    elapsed: float | None = None,
    label: str | None = None,
) -> Group:
    """Render a streaming thought summary without thought content"""
    header = Text()
    emoji = ui_for_render().get(path="symbols.thinking_emoji")

    if label is None:
        label = _i18n(key="status.thinking")

    header.append(f"{emoji} {label}", style=_theme(role="dim_alt"))

    if elapsed is not None:
        header.append("  ")
        header.append(format_duration(max(1, elapsed)), style=_theme(role="success"))

    try:
        terminal_width = os.get_terminal_size().columns
    except OSError:
        terminal_width = 80

    formatted = collapsed_thought_text(text=text, base_style=ui_for_render().get(path="styles.thought"))
    lines = _wrapped_lines(
        text=formatted.plain,
        width=max(20, terminal_width - 6),
    )
    summary = Text(
        "  " + ui_for_render().get(path="symbols.summary_prefix"),
        style=_theme(role="dim_text"),
    )
    summary.append_text(
        styled_count_text(
            _i18n(key="compact.reasoning_stream", n=lines),
            lines,
            base_style=f"{ui_for_render().get(path='styles.emphasis')} {_theme(role='dim_text')}",
            number_style=f"{ui_for_render().get(path='styles.strong')} {_theme(role='info')}",
        )
    )
    return Group(header, summary)
