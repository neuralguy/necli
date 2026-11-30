import re
from typing import ClassVar

from rich import box
from rich.align import Align
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import Markdown, TableElement
from rich.markup import escape as rich_escape
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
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


def _inline_prose(text: str) -> Text:
    """Style prose emphasis without interpreting literal code examples"""
    out = rich_escape(text)
    # Match bold Markdown surrounded by double asterisks on one line
    out = re.sub(r"\*\*([^*\n]+?)\*\*", r"[bold]\1[/bold]", out)
    # Match single-asterisk italic Markdown without consuming bold markers
    out = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"[italic]\1[/italic]", out)
    return Text.from_markup(text=out)


def inline_md(text: str) -> Text:
    """Render supported inline Markdown using the active text styles"""
    ui = ui_for_render()
    result = Text(style=ui.get(path="styles.plain"))
    start = 0
    # Match same-line code spans enclosed by equal-length runs of backticks
    for span in re.finditer(pattern=r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", string=text):
        result.append_text(_inline_prose(text=text[start:span.start()]))
        result.append(text=span[2], style=ui.get(path="styles.inline_code"))
        start = span.end()

    result.append_text(_inline_prose(text=text[start:]))
    return result


class ResponseTable(TableElement):
    """Compact, high-contrast table used in AI responses"""

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Produce the compact Rich table representation"""
        table = Table(
            box=getattr(box, ui_for_render().get(path="borders.markdown_table")),
            border_style="markdown.table.border",
            header_style="markdown.table.header",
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

    def __init__(
        self, markup: str, *, leading_list_space: bool = True, style: str | None = None,
    ) -> None:
        """Use the theme for body text and code, with an optional body style override"""
        if style is None:
            style = ui_for_render().get(path="styles.plain")

        super().__init__(markup=markup, style=style)
        self.code_theme = syntax_theme()
        self.leading_list_space = leading_list_space

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Render Markdown with the active appearance instead of Rich's default colors"""
        ui = ui_for_render()
        styles = {f"markdown.{name}": value for name, value in ui.get(path="markdown_styles").items()}
        styles.update({
            "markdown.code": ui.get(path="styles.inline_code"),
            "markdown.code_block": "none",
        })

        with console.use_theme(theme=Theme(styles=styles, inherit=False)):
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
        super().__init__(markup=markup, style=style)

        for token in self.parsed:
            for child in token.children or ():
                if child.type == "softbreak":
                    child.type = "hardbreak"
