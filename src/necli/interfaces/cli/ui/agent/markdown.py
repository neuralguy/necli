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
from rich.theme import Theme

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.syntax import syntax_theme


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
            box=getattr(box, ui_for_render().get(path="borders.markdown_table")),
            border_style=t(role="muted"),
            header_style=f"{ui_for_render().get(path='styles.strong')} {t(role='accent')}",
            pad_edge=True,
            padding=tuple(ui_for_render().get(path="paddings.markdown_table")),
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

    def __init__(self, markup: str, *, leading_list_space: bool = True, **kwargs) -> None:
        """Use inherited token colors for fenced and inline Markdown code"""
        super().__init__(markup=markup, **kwargs)
        self.code_theme = syntax_theme()
        self.inline_code_theme = self.code_theme
        self.leading_list_space = leading_list_space

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Render inline code with the configured style instead of the Rich default"""
        with console.use_theme(
            theme=Theme(
                styles={"markdown.code": ui_for_render().get(path="styles.inline_code")}
            )
        ):
            leading_list = bool(
                not self.leading_list_space
                and self.parsed
                and self.parsed[0].type in ("bullet_list_open", "ordered_list_open")
            )

            for segment in super().__rich_console__(console=console, options=options):
                if leading_list and segment.text == "\n":
                    continue

                leading_list = False
                yield segment


class ThoughtMarkdown(ResponseMarkdown):
    """Markdown for thoughts that preserves soft line breaks and stays muted"""

    def __init__(self, markup: str, *, style: str) -> None:
        """Parse reasoning Markdown and preserve soft line breaks"""
        super().__init__(
            markup,
            style=style,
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
        pale = Style.parse(style_definition=ui_for_render().get(path="styles.secondary"))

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
