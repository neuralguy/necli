"""Build small Rich text fragments shared by compact terminal renderers

Functions:
    styled_count_text - Styles a count embedded in a translated message
    inline_markdown_text - Renders supported inline Markdown while preserving a base style
"""

from __future__ import annotations

import re

from rich.errors import MarkupError
from rich.markup import escape
from rich.text import Text

from config.logger import logger


def styled_count_text(
    message: str,
    n: int,
    *,
    prefix: str = "",
    base_style: str = "",
    number_style: str = "bold",
) -> Text:
    """Style a count embedded in a translated message"""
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
    code_style: str = "cyan",
) -> Text:
    """Render supported inline Markdown while preserving a caller-provided base style"""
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
        logger.debug("Rendered text contained invalid Rich markup", exc_info=True)
        return Text(text, style=base_style)
