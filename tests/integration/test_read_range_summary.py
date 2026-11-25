from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.core.models.tools import ToolCall
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.tools.files.read import TOOL
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.tool_renderer import compact_summary_line
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import t


@pytest.mark.parametrize("language,label,empty", [("ru", "строки", "0 строк"), ("en", "lines", "0 lines")])
@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize(
    "total,offset,limit,interval",
    [(1001, 1, 500, "2–501"), (1001, 501, 500, "502–1001"), (7, 6, 500, "7–7"), (1, 0, 500, "1–1"), (0, 0, 500, "")],
)
def test_read_summary_displays_actual_range(
    tmp_path: Path,
    language: str,
    label: str,
    empty: str,
    directory: bool,
    total: int,
    offset: int,
    limit: int,
    interval: str,
) -> None:
    """Render actual file and directory intervals including EOF and empty sources"""
    path = tmp_path / "source"

    if directory:
        path.mkdir()

        for index in range(total):
            (path / f"entry-{index:04d}").touch()

    else:
        path.write_text(data="\n".join(f"row-{index}" for index in range(total)), encoding="utf-8")

    args = {"path": str(path), "offset": offset, "limit": limit}
    result = TOOL.handler(call=ToolCall(command="read", tool_name="read", args=args))
    settings = UiSettingsAdapter(
        general=SimpleNamespace(get=lambda *, key, default=None: default),
        file=tmp_path / "ui.toml",
    )
    ui = UiDependencies(
        settings=settings,
        localization=SimpleNamespace(t=partial(t, language=language)),
        display=None,
    )
    summary = compact_summary_line(
        tool_name="read",
        args=args,
        result=result,
        cmd="read",
        workdir=str(tmp_path),
        relative_path=lambda *, path, workdir: str(Path(path).relative_to(workdir)),
        ui=ui,
        token_counter=None,
    )

    if total:
        expected = f"{label} {interval}"
    else:
        expected = empty

    assert result.status == "ok"
    assert summary == f"source{settings.get(key='symbols.separator')}{expected}"


@pytest.mark.parametrize("expanded", [False, True])
def test_read_range_reaches_rendered_tool_block(
    tmp_path: Path, bound_ui_settings, monkeypatch, expanded: bool
) -> None:
    """Show the actual interval through the full tool renderer in either block mode"""
    path = tmp_path / "source.txt"
    path.write_text(data="one\ntwo\nthree", encoding="utf-8")
    args = {"path": str(path), "offset": 2, "limit": 500}
    call = ToolCall(command="read", tool_name="read", args=args)
    result = TOOL.handler(call=call)
    blocks = []
    monkeypatch.setattr(
        tool_view, "is_block_expanded", lambda *, block_name: expanded
    )
    monkeypatch.setattr(
        tool_view, "print_block", lambda *, renderable: blocks.append(renderable)
    )
    tool_view._show_tool_compact(
        call=call, result=result, cmd="read", tool_name="read", args=args
    )
    ui, _ = tool_view._render_dependencies()
    expected = (
        f"{tool_view._relative_display_path(path=str(path), workdir=tool_view.get_working_dir())}"
        f"{ui.settings.get(key='symbols.separator')}"
        f"{ui.localization.t(key='compact.line_range', start=3, end=3)}"
    )
    assert len(blocks) == 1
    assert blocks[0].renderables[1].plain.strip().endswith(expected)
