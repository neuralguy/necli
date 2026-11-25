from __future__ import annotations

import re

from rich.errors import MarkupError
from rich.markup import escape
from rich.text import Text

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render


def styled_count_text(
    message: str,
    n: int,
    *,
    prefix: str = "",
    base_style: str = "",
    number_style: str | None = None,
) -> Text:
    """Style a count embedded in a translated message"""
    if number_style is None:
        number_style = ui_for_render().get(path="styles.strong")

    result = Text(prefix + message, style=base_style)
    marker = str(n)
    start = message.find(marker)

    if start >= 0:
        start += len(prefix)
        result.stylize(number_style, start, start + len(marker))

    return result


def inline_markdown_text(
    text: str,
    *,
    base_style: str = "",
    code_style: str | None = None,
) -> Text:
    """Render supported inline Markdown while preserving a caller-provided base style"""
    if code_style is None:
        code_style = ui_for_render().get(path="styles.inline_code")

    source = text

    # This pattern matches Markdown image or link syntax and captures the visible label
    source = re.sub(r"!?\[([^]\n]+)\]\([^)]*\)", r"\1", source)
    source = escape(source)

    # This pattern matches same-line Markdown bold spans delimited by double asterisks
    source = re.sub(r"\*\*([^*\n]+?)\*\*", r"[bold]\1[/bold]", source)

    # This pattern matches same-line Markdown strike spans delimited by double tildes
    source = re.sub(r"~~([^~\n]+?)~~", r"[strike]\1[/strike]", source)

    # This pattern matches same-line Markdown italic spans delimited by single asterisks
    source = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"[italic]\1[/italic]", source)

    # This pattern matches same-line Markdown inline-code spans delimited by backticks
    source = re.sub(r"`([^`\n]+?)`", f"[{code_style}]\\1[/{code_style}]", source)

    try:
        return Text.from_markup(source, style=base_style)
    except MarkupError:
        return Text(text, style=base_style)
