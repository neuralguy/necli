from functools import partial
from pathlib import Path

import pytest
from rich.console import Console
from rich.style import Style

from necli.interfaces.cli.ui.agent.stream_view import render_partial_tool
from necli.interfaces.cli.ui.agent.tool_renderer import compact_title_text, file_link_style
from necli.interfaces.cli.ui.agent.tool_view import _render_dependencies
from necli.interfaces.cli.ui.configuration.themes import t


@pytest.mark.parametrize(
    ("tool_name", "args", "argument"),
    [
        ("shell", {"command": "pwd"}, "pwd"),
        ("read", {"path": "/tmp/file.txt"}, "/tmp/file.txt"),
    ],
)
def test_completed_arguments_use_muted_theme_color(
    bound_ui_settings, tool_name: str, args: dict, argument: str
) -> None:
    """Render muted arguments while preserving tool emphasis and file links"""
    ui, _ = _render_dependencies()
    title = compact_title_text(
        tool_name=tool_name,
        args=args,
        workdir="/tmp",
        display_metadata=lambda *, tool_name: ("Tool", "red"),
        format_path=lambda *, path, workdir: path,
        title_arg=lambda *, tool_name: "command",
        expanded=lambda *, block_name: False,
        link_style=partial(file_link_style, resolve_path=lambda *, path: Path(path)),
        ui=ui,
    )
    console = Console(color_system="truecolor")
    argument_style = title.get_style_at_offset(
        console=console, offset=title.plain.index(argument)
    )

    assert argument_style.color == Style.parse(
        style_definition=t(role="dim_text", settings=bound_ui_settings)
    ).color
    assert title.get_style_at_offset(console=console, offset=0).color == Style.parse(
        style_definition="red"
    ).color

    if tool_name == "read":
        assert argument_style.link == "file:///tmp/file.txt"
    else:
        assert not argument_style.bold
        assert argument_style.link is None


@pytest.mark.parametrize("body", ['{"command":"pwd"}', '{"command":"pwd', "{}"])
def test_live_arguments_use_muted_theme_color(bound_ui_settings, body: str) -> None:
    """Render complete and partial live arguments without changing empty headings"""
    group = render_partial_tool(body=body, tool_name="shell", spinner_frame="*")
    header = list(group.renderables)[0]
    console = Console(color_system="truecolor")

    if body == "{}":
        assert "(" not in header.plain
        return

    argument_style = header.get_style_at_offset(
        console=console, offset=header.plain.index("pwd")
    )
    assert argument_style.color == Style.parse(
        style_definition=t(role="dim_text", settings=bound_ui_settings)
    ).color
    assert not argument_style.bold
