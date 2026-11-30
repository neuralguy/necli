from io import StringIO

from pygments.style import Style as PygmentsStyle
from pygments.token import string_to_tokentype
from rich.cells import cell_len
from rich.console import Console, Group
from rich.syntax import PygmentsSyntaxTheme, Syntax
from rich.table import Table
from rich.text import Text

from necli.interfaces.cli.ui.agent.renderer_primitives import tool_summary_prefix
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.text_layout import visible_width


def render_theme_preview(
    colors: dict, width: int = 76, *, configuration: dict | None = None, paint_background: bool = False,
) -> str:
    """Render a compact grid of tool and agent blocks without applying a theme"""
    if configuration is None:
        configuration = {
            key: ui_for_render().get(path=key)
            for key in ("tools", "styles", "symbols", "syntax", "diff_colors", "spacing")
        }

    gap = 3
    columns = 3 if width >= 3 * 33 + 2 * gap else 2 if width >= 2 * 26 + gap else 1
    column_width = (width - gap * (columns - 1)) // columns

    if columns > 1:
        column_width = min(column_width, 35)

    styles = configuration["styles"]
    symbols = configuration["symbols"]
    spacing = configuration["spacing"]
    summary_prefix = tool_summary_prefix(
        marker=symbols["summary_prefix"],
        indent=spacing["tool_summary_indent"],
        gap=spacing["tool_summary_gap"],
    )
    number_gap = " " * spacing["file_preview_line_number_gap"]
    right_margin = spacing["file_preview_right_margin"]
    summary_gutter = " " * visible_width(s=summary_prefix)
    syntax = configuration["syntax"]
    syntax_style = type(
        "PreviewStyle",
        (PygmentsStyle,),
        {
            "background_color": syntax["background"],
            "highlight_color": syntax["highlight"],
            "styles": {
                string_to_tokentype(s=token): value
                for token, value in syntax["tokens"].items()
            },
        },
    )

    def header(*, tool: str, argument: str = "") -> Text:
        """Build one configured sample header"""
        entry = configuration["tools"][tool]
        label = f"{entry['emoji']} {entry['label']}".strip()

        label_style = f"{styles['strong']} {colors[entry['color_role']]}"
        title = Text(text=label, style=label_style)

        if argument:
            title.append(text="(")
            title.append(text=argument, style=f"not bold {colors['dim_text']}")
            title.append(text=")")

        title.append(text=f"  {symbols['done']}", style=colors["success"])
        return title

    def summary(*, text: str, role: str = "info") -> Text:
        """Render the shared tool summary indentation and marker"""
        return Text(text=f"{summary_prefix}{text}", style=colors[role])

    def file_preview_width(index: int) -> int:
        if (index + 1) % columns == 0:
            return column_width - right_margin

        return column_width

    def code(*, source: str, width: int) -> Group:
        """Render numbered source rows with the same gutter and background as tool output"""
        highlighted = Syntax(
            code=source, lexer="python", theme=PygmentsSyntaxTheme(theme=syntax_style),
        ).highlight(code=source)
        rows = []

        for index, line in enumerate(highlighted.split(separator="\n"), start=1):
            row = Text(text=f"{summary_gutter}{index}{number_gap}", style=colors["fg_primary"])
            line.set_length(new_length=max(1, width - visible_width(s=row.plain)))
            line.stylize(style=f"on {colors['bg_thinking']}")
            row.append_text(text=line)
            rows.append(row)

        return Group(*rows)

    patch = [
        header(tool="patch_file", argument="test.py"),
        summary(text="~2", role="warning"),
    ]

    patch_width = file_preview_width(index=3)

    for number, prefix, source, role in (
        (1, configuration["diff_colors"]["prefix_delete"], "old = True", "del"),
        (2, configuration["diff_colors"]["prefix_delete"], "count = 1", "del"),
        (1, configuration["diff_colors"]["prefix_add"], "new = True", "add"),
        (2, configuration["diff_colors"]["prefix_add"], "count = 2", "add"),
    ):
        row = Text(text=f"{summary_gutter}{number}{number_gap}", style=colors["fg_primary"])
        content = Text(text=f"{prefix}{source}", style=f"{colors[f'diff_{role}_fg']} on {colors[f'diff_{role}_bg']}")
        content.set_length(new_length=max(1, patch_width - visible_width(s=row.plain)))
        row.append_text(text=content)
        patch.append(row)

    shell_rows = []

    for index, line in enumerate(("app.py", "test.py", "config.toml", "README.md", "tests/")):
        if index == 0:
            prefix = summary_prefix
        else:
            prefix = summary_gutter

        shell_rows.append(Text(text=f"{prefix}{line}", style=colors["fg_primary"]))

    thoughts = []

    for index, line in enumerate((
        "Inspect the input", "Find the handler", "Check return values",
        "Update the code", "Run focused tests", "Review the changes",
    )):
        prefix = " " * cell_len(text=f"{symbols['thinking_emoji']} ")

        if index == 0:
            prefix = f"{symbols['thinking_emoji']} "

        row = Text(text=prefix, style=colors["dim_text"])
        content = line + " " * max(0, column_width - cell_len(prefix) - cell_len(line))
        row.append(text=content, style=f"{styles['thought']} {colors['dim_text']} on {colors['bg_thinking']}")
        thoughts.append(row)

    working_rows = []

    for branch, label, requests, calls in (
        (symbols["summary_branch"], "main", 2, 3),
        (symbols["summary_last"], "subagents", 1, 2),
    ):
        row = Text(text=branch.lstrip(" "), style=colors["dim_text"])
        row.append(
            text=f"{label} {requests} {symbols['requests']}{symbols['separator']}"
            f"{calls} {symbols['calls']}{symbols['separator']}"
            f"{symbols['cache_tokens']}0 {symbols['input_tokens']}64 {symbols['output_tokens']}8",
            style=colors["fg_primary"],
        )
        working_rows.append(row)

    plan_indent = " " * spacing["plan_indent"]
    separator = symbols["separator"]
    samples = [
        Group(
            header(tool="read", argument="4 files"),
            summary(text=f"test.py{separator}lines 1-3 of 8"),
            Text(text=f"{summary_gutter}apps.py{separator}lines 1-3 of 9", style=colors["info"]),
            Text(text=f"{summary_gutter}main.py{separator}lines 1-3 of 7", style=colors["info"]),
            Text(text=f"{summary_gutter}util.py{separator}lines 1-3 of 6", style=colors["info"]),
        ),
        Group(
            header(tool="grep", argument="value"),
            summary(text="2 matches:"),
            Text(text=f"{summary_gutter}test.py:", style=colors["info"]),
            Text(text=f"{summary_gutter}  Line 1: value = 42", style=colors["info"]),
            Text(text=f"{summary_gutter}  Line 2: value += 1", style=colors["info"]),
        ),
        Group(
            header(tool="create_file", argument="app.py"),
            summary(text="3 lines"),
            code(
                source='def greet():\n    return "hello"\ngreet()',
                width=file_preview_width(index=2),
            ),
        ),
        Group(*patch),
        Group(
            header(tool="shell", argument="ls"),
            *shell_rows,
        ),
        Group(*thoughts),
        Group(
            Text(
                text=f"{configuration['tools']['plan']['emoji']} Plan [1/3]",
                style=f"{styles['strong']} {colors['info']}",
            ).append(text="  Ctrl+O", style=f"not bold {styles['secondary']}"),
            Text(text=f"{plan_indent}1. {symbols['plan_done']} Read", style=colors["success"]),
            Text(text=f"{plan_indent}2. {symbols['plan_active']} Update", style=f"{styles['strong']} {colors['info']}"),
            Text(text=f"{plan_indent}3. {symbols['plan_pending']} Test", style=styles["secondary"]),
        ),
        Group(
            Text(text="Working", style=f"{styles['strong']} {colors['accent']}").append(
                text=" (model) 3s", style=f"not bold {styles['secondary']}",
            ),
            *working_rows,
        ),
    ]
    output = StringIO()
    console = Console(
        file=output, highlight=False, force_terminal=True,
        width=width, color_system="truecolor",
    )
    rows = []
    middle_width = column_width

    if columns == 3:
        middle_width = min(column_width, max(
            console.measure(renderable=samples[index]).maximum for index in (1, 4)
        ))

    for start in range(0, len(samples), columns):
        grid = Table.grid(padding=(0, gap, 0, 0), expand=False)
        row_samples = samples[start : start + columns]

        for index, _ in enumerate(row_samples):
            cell_width = middle_width if index == 1 and len(row_samples) == 3 else column_width
            grid.add_column(width=cell_width, overflow="crop", no_wrap=True)

        grid.add_row(*row_samples)
        rows.append(grid)

        if start + columns < len(samples):
            rows.append(Text(text=""))

    style = f"{colors['fg_primary']} on {colors['bg_output']}" if paint_background else None
    console.print(Group(*rows), style=style)
    return output.getvalue()
