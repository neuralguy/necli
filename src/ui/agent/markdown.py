"""Render assistant Markdown and shared Markdown presentation helpers

Classes:
    ResponseTable - Renders compact Markdown tables used in assistant responses
        __rich_console__ - Produces the Rich table representation
    ResponseMarkdown - Selects the response table renderer for Markdown tables
    ThoughtMarkdown - Renders muted reasoning Markdown with preserved soft breaks
        __init__ - Parses reasoning Markdown and converts soft breaks to hard breaks
        __rich_console__ - Applies muted reasoning styles to rendered segments

Functions:
    starts_table - Reports whether text begins with a Markdown table
    is_markdown_block - Reports whether text begins with a block-level Markdown construct
    inline_md - Converts supported inline Markdown syntax to Rich markup
"""

import re
from typing import ClassVar

from rich import box
from rich.align import Align
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import Markdown, TableElement
from rich.markup import escape as rich_escape
from rich.segment import Segment
from rich.style import Style
from rich.table import Table

from config.themes import t


def starts_table(text: str) -> bool:
    """Report whether text begins with a Markdown table"""
    lines = text.splitlines()

    if len(lines) < 2 or "|" not in lines[0]:
        return False

    # Match a GitHub-flavored Markdown table separator row
    separator = re.match(
        pattern=r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+(?:\s*:?-{3,}:?\s*)?\|?\s*$",
        string=lines[1],
    )
    return bool(separator)


def is_markdown_block(first_line: str, rest: str) -> bool:
    """Report whether text begins with a block-level Markdown construct"""
    # Match common block-level Markdown markers at the beginning of the first line
    starts_block = re.match(r"^\s*(#{1,6}\s|[-*+]\s|\d+\.\s|>\s|```|~~~)", first_line)

    if rest:
        table_text = first_line + "\n" + rest
    else:
        table_text = first_line

    return bool(starts_block or starts_table(text=table_text))


def inline_md(text: str) -> str:
    """Convert supported inline Markdown syntax to Rich markup"""
    out = rich_escape(text)
    # Match bold Markdown surrounded by double asterisks on one line
    out = re.sub(r"\*\*([^*\n]+?)\*\*", r"[bold]\1[/bold]", out)
    # Match single-asterisk italic Markdown without consuming bold markers
    out = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"[italic]\1[/italic]", out)
    # Match inline code surrounded by backticks on one line
    out = re.sub(r"`([^`\n]+?)`", f"[{t(role='info')}]\\1[/{t(role='info')}]", out)
    return out


class ResponseTable(TableElement):
    """Compact, high-contrast table used in AI responses"""

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Produce the compact Rich table representation"""
        table = Table(
            box=box.SQUARE,
            border_style=t(role="muted"),
            header_style=f"bold {t(role='accent')}",
            pad_edge=True,
            padding=(0, 1),
            collapse_padding=True,
            show_edge=True,
            show_lines=True,
        )

        if self.header is not None and self.header.row is not None:
            for column in self.header.row.cells:
                table.add_column(Align.left(column.content.copy()), justify="left")

        if self.body is not None:
            for row in self.body.rows:
                table.add_row(*(Align.left(cell.content) for cell in row.cells))

        yield table


class ResponseMarkdown(Markdown):
    """Markdown with the response-specific table element"""

    elements: ClassVar = {**Markdown.elements, "table_open": ResponseTable}


class ThoughtMarkdown(ResponseMarkdown):
    """Markdown for thoughts that preserves soft line breaks and stays muted"""

    def __init__(self, markup: str, *, style: str) -> None:
        """Parse reasoning Markdown and preserve soft line breaks"""
        super().__init__(
            markup,
            style=style,
            code_theme="monokai",
            inline_code_theme="monokai",
        )
        self._muted_style = style

        for token in self.parsed:
            for child in token.children or ():
                if child.type == "softbreak":
                    child.type = "hardbreak"

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Apply muted reasoning styles to rendered segments"""
        muted = console.get_style(self._muted_style)
        pale = Style(dim=True)

        for segment in super().__rich_console__(console, options):
            if segment.control:
                yield segment
                continue

            current = console.get_style(segment.style or "none")

            if current.color == muted.color:
                if current.bold:
                    current += Style(color=t(role="accent"))
                elif current.italic:
                    current += Style(color=t(role="purple"))
                elif current.strike:
                    current += Style(color=t(role="warning"))

            yield Segment(segment.text, current + pale)
