from functools import partial
from pathlib import Path

from rich.console import Console

from necli.interfaces.cli.ui.agent.tool_renderer import compact_title_text, file_link_style
from necli.interfaces.cli.ui.agent.tool_view import _render_dependencies


def test_file_argument_links_to_resolved_path(bound_ui_settings) -> None:
    """Render file argument links with the bound UI settings"""
    ui, _ = _render_dependencies()
    title = compact_title_text(
        tool_name="read",
        args={"path": "/tmp/file.txt"},
        workdir="/tmp",
        display_metadata=lambda *, tool_name: ("Tool", "red"),
        format_path=lambda *, path, workdir: path,
        title_arg=lambda *, tool_name: "command",
        expanded=lambda *, block_name: False,
        link_style=partial(file_link_style, resolve_path=lambda *, path: Path(path)),
        ui=ui,
    )
    argument_style = title.get_style_at_offset(
        console=Console(color_system="truecolor"), offset=title.plain.index("/tmp/file.txt")
    )

    assert argument_style.link == "file:///tmp/file.txt"
