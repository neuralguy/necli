from io import StringIO

from pygments.style import Style as PygmentsStyle
from pygments.token import string_to_tokentype
from rich.cells import cell_len
from rich.console import Console, Group
from rich.syntax import PygmentsSyntaxTheme, Syntax
from rich.table import Table
from rich.text import Text

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render


def render_theme_preview(
    colors: dict, width: int = 76, *, configuration: dict | None = None,
) -> str:
    """Render a compact grid of tool and agent blocks without applying a theme"""
    if configuration is None:
        configuration = {
            key: ui_for_render().get(path=key)
            for key in ("tools", "styles", "symbols", "syntax", "diff_colors")
        }

    columns = max(1, min(3, width // 26))
    column_width = (width - (columns - 1)) // columns
    styles = configuration["styles"]
    symbols = configuration["symbols"]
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

        if argument:
            label = f"{label}({argument})"

        title = Text(text=label, style=f"{styles['strong']} {colors[entry['color_role']]}")
        title.append(text=f"  {symbols['done']}", style=colors["success"])
        return title

    def summary(*, text: str, role: str = "info") -> Text:
        """Render the shared tool summary indentation and marker"""
        return Text(text=f"  {symbols['summary_prefix'].rstrip()} {text}", style=colors[role])

    def code(*, source: str) -> Group:
        """Render numbered source rows with the same gutter and background as tool output"""
        highlighted = Syntax(
            code=source, lexer="python", theme=PygmentsSyntaxTheme(theme=syntax_style),
        ).highlight(code=source)
        rows = []

        for index, line in enumerate(highlighted.split(separator="\n"), start=1):
            row = Text(text=f"      {index} ", style=colors["fg_primary"])
            line.set_length(new_length=max(1, column_width - 8))
            line.stylize(style=f"on {colors['bg_thinking']}")
            row.append_text(text=line)
            rows.append(row)

        return Group(*rows)

    patch = [
        header(tool="patch_file", argument="test.py"),
        summary(text="1 changed, +1 added, -1 removed", role="warning"),
    ]

    for number, prefix, source, role in (
        (1, configuration["diff_colors"]["prefix_delete"], "old = True", "del"),
        (1, configuration["diff_colors"]["prefix_add"], "new = True", "add"),
        (2, configuration["diff_colors"]["prefix_delete"], "count = 1", "del"),
        (2, configuration["diff_colors"]["prefix_add"], "count = 2", "add"),
    ):
        row = Text(text=f"      {number} ", style=colors["fg_primary"])
        content = f"{prefix}{source}"
        content += " " * max(0, column_width - 8 - cell_len(content))
        row.append(
            text=content,
            style=f"{colors[f'diff_{role}_fg']} on {colors[f'diff_{role}_bg']}",
        )
        patch.append(row)

    shell_rows = []

    for index, line in enumerate(("app.py", "test.py", "config.toml", "README.md", "tests/"), start=1):
        if index == 1:
            prefix = f"  {symbols['summary_prefix'].rstrip()} {index} "
        else:
            prefix = f"    {index} "

        shell_rows.append(Text(text=f"{prefix}{line}", style=colors["fg_primary"]))

    thoughts = []

    for index, line in enumerate(("Inspect the input", "Find the handler", "Check return values", "Update the code", "Run focused tests")):
        prefix = "     "

        if index == 0:
            prefix = f"   {symbols['summary_prefix']}"

        row = Text(text=prefix, style=colors["dim_text"])
        content = line + " " * max(0, column_width - cell_len(prefix) - cell_len(line))
        row.append(text=content, style=f"{styles['thought']} {colors['dim_text']} on {colors['bg_thinking']}")
        thoughts.append(row)

    working_rows = []

    for branch, label, requests, calls in (
        (symbols["summary_branch"], "main", 2, 3),
        (symbols["summary_last"], "sub", 1, 2),
    ):
        row = Text(text=branch, style=colors["dim_text"])
        row.append(
            text=f"{label} {requests} {symbols['requests']}{symbols['separator']}"
            f"{calls} {symbols['calls']}{symbols['separator']}"
            f"{symbols['cache_tokens']}0 {symbols['input_tokens']}128 {symbols['output_tokens']}64",
            style=colors["fg_primary"],
        )
        working_rows.append(row)

    samples = [
        Group(
            header(tool="read", argument="test.py"),
            summary(text="test.py · 1 line"),
            code(source="value = 42"),
        ),
        Group(
            header(tool="grep", argument="value"),
            summary(text="3 results in 1 file"),
            Text(text="  test.py:1: value = 42", style=colors["info"]),
            Text(text="  test.py:2: value += 1", style=colors["info"]),
            Text(text="  test.py:3: print(value)", style=colors["info"]),
        ),
        Group(
            header(tool="create_file", argument="app.py"),
            summary(text="3 lines"),
            code(source='def greet():\n    return "hello"\ngreet()'),
        ),
        Group(*patch),
        Group(
            header(tool="shell", argument="ls"),
            *shell_rows,
        ),
        Group(
            Text(text=f"{symbols['thinking_emoji']} Thinking", style=colors["dim_alt"]),
            *thoughts,
        ),
        Group(
            Text(text="Working  3s", style=f"{styles['strong']} {colors['accent']}"),
            *working_rows,
        ),
        Group(
            Text(
                text=f"{configuration['tools']['plan']['emoji']} Plan [1/3]  Ctrl+O",
                style=f"{styles['strong']} {colors['info']}",
            ),
            Text(text=f"   1. {symbols['plan_done']} Read", style=colors["success"]),
            Text(text=f"   2. {symbols['plan_active']} Update", style=colors["info"]),
            Text(text=f"   3. {symbols['plan_pending']} Test", style=styles["secondary"]),
        ),
    ]
    output = StringIO()
    console = Console(
        file=output, highlight=False, force_terminal=True,
        width=width, color_system="truecolor",
    )
    rows = []

    for start in range(0, len(samples), columns):
        grid = Table.grid(padding=(0, 1), expand=False)
        row_samples = samples[start : start + columns]

        for index, sample in enumerate(row_samples):
            cell_width = column_width

            if columns == 3 and index == 1:
                cell_width = min(column_width, console.measure(renderable=sample).maximum)

            grid.add_column(width=cell_width, overflow="crop", no_wrap=True)

        grid.add_row(*row_samples)
        rows.append(grid)

        if columns >= 3 and start + columns < len(samples):
            rows.append(Text(text=""))

    console.print(Group(*rows))
    return output.getvalue()
