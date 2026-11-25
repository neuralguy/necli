from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from necli.application.agent.context import AgentContext
from necli.application.agent.messages import build_structured_tool_results
from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.history_mapper import build_native_tool_messages
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.read import TOOL
from necli.infrastructure.tools.runtime.result_cache import ResultCache


@pytest.mark.parametrize("offset,limit", [(1, 1000), (2, 3), (7, 1000)])
def test_large_selected_range_reaches_main_and_subagent_messages(
    tmp_path: Path, offset: int, limit: int
) -> None:
    """Preserve every selected character through real file reads and model message mapping"""
    path = tmp_path / "large.txt"
    lines = [f"row-{index}:" + "контекст" * 2000 for index in range(1, 8)]
    path.write_text(data="\n".join(lines), encoding="utf-8")
    call = ToolCall(
        command="read",
        tool_name="read",
        args={"path": str(path), "offset": offset, "limit": limit},
        id="read-range",
    )
    result = TOOL.handler(call=call)
    end = min(offset + limit - 1, len(lines))

    if offset == 1 and end == len(lines):
        header = f"Read file {path}, lines {offset}-{end}:"
    else:
        header = f"Read file {path}, lines {offset}-{end} of {len(lines)}:"

    expected = f"{header}\n" + "\n".join(
        f"{index}: {lines[index - 1]}" for index in range(offset, end + 1)
    )

    assert result.status == "ok"
    assert result.output == expected
    assert result.data["line_count"] == end - offset + 1
    assert (result.effects[0].start, result.effects[0].end) == (offset, end)
    context = AgentContext(
        result_cache=ResultCache(),
        tool_catalog=SimpleNamespace(get=lambda **kwargs: None),
    )
    structured = build_structured_tool_results(
        results=[result], calls=[call], round_index=1, context=context
    )
    native_calls = [{"name": "read", "id": call.id, "args": call.args}]
    messages = build_native_tool_messages(pending_calls=native_calls, tool_results=structured)
    assert messages[0].content == expected
    runner = SimpleNamespace(messages=[])
    _ApiSubagentRunner._append_tool_results_native(
        self=runner, tool_calls=native_calls, results=[result]
    )
    assert runner.messages[0].content == expected
    assert runner.messages[0].tool_call_id == call.id


@pytest.mark.parametrize("suffix", [".csv", ".tsv", ".xlsx"])
@pytest.mark.parametrize("offset,limit", [(1, 1000), (151, 5), (300, 1000)])
def test_table_pagination_uses_all_rows(
    tmp_path: Path, suffix: str, offset: int, limit: int
) -> None:
    """Read complete tables and paginate their middle and final extracted lines"""
    path = tmp_path / f"table{suffix}"
    rows = [["key", "value"]] + [[f"row-{index}", str(index)] for index in range(300)]
    extracted = ["| key | value |", "| --- | --- |"]
    extracted.extend(f"| row-{index} | {index} |" for index in range(300))

    if suffix == ".xlsx":
        workbook = Workbook()
        worksheet = workbook.active

        for row in rows:
            worksheet.append(row)

        workbook.save(filename=path)
        workbook.close()
        extracted = ["## Sheet: Sheet", "", *extracted]
    else:
        delimiter = ","

        if suffix == ".tsv":
            delimiter = "\t"

        path.write_text(data="\n".join(delimiter.join(row) for row in rows), encoding="utf-8")

    result = TOOL.handler(
        call=ToolCall(
            command="read",
            tool_name="read",
            args={"path": str(path), "offset": offset, "limit": limit},
        )
    )
    end = min(offset + limit - 1, len(extracted))

    if offset == 1 and end == len(extracted):
        expected_body = "\n".join(extracted)
    else:
        expected_body = "\n".join(
            f"{index}: {extracted[index - 1]}" for index in range(offset, end + 1)
        )

    assert result.status == "ok"
    assert result.output.split("\n", 1)[1] == expected_body
    assert result.data["line_count"] == end - offset + 1
    assert (result.effects[0].start, result.effects[0].end) == (offset, end)


@pytest.mark.parametrize("directory", [False, True])
def test_read_reports_out_of_bounds_offset(tmp_path: Path, directory: bool) -> None:
    """Reject offsets past the available file lines or directory entries"""
    path = tmp_path / "source"

    if directory:
        path.mkdir()
        (path / "entry").touch()
    else:
        path.write_text(data="one line", encoding="utf-8")

    result = TOOL.handler(
        call=ToolCall(
            command="read", tool_name="read", args={"path": str(path), "offset": 2, "limit": 1}
        )
    )
    assert result.status == "error"
    assert result.exit_code == 1
    assert result.output.endswith("Line offset 2 is out of bounds for 1 lines")


def test_directory_pagination_returns_sorted_requested_entries(tmp_path: Path) -> None:
    """Apply the same line interval to sorted directory entries"""
    (tmp_path / "c.txt").touch()
    (tmp_path / "a.txt").touch()
    (tmp_path / "b").mkdir()
    result = TOOL.handler(
        call=ToolCall(
            command="read", tool_name="read", args={"path": str(tmp_path), "offset": 2, "limit": 1}
        )
    )
    assert result.status == "ok"
    assert result.output == f"Read directory {tmp_path}, elements 2-2 of 3:\n2: b/"
    assert result.data["line_count"] == 1
    assert (result.effects[0].start, result.effects[0].end) == (2, 2)


@pytest.mark.parametrize("directory", [False, True])
def test_empty_sources_report_zero_lines(tmp_path: Path, directory: bool) -> None:
    """Return an empty result without inventing a line in its metadata"""
    path = tmp_path / "empty"

    if directory:
        path.mkdir()
    else:
        path.touch()

    result = TOOL.handler(
        call=ToolCall(
            command="read", tool_name="read", args={"path": str(path), "offset": 1, "limit": 1000}
        )
    )
    assert result.status == "ok"

    if directory:
        assert result.output == f"Read directory {path}, 0 elements:"
    else:
        assert result.output == f"Read file {path}, 0 lines:"
    assert result.data["line_count"] == 0
    assert (result.effects[0].start, result.effects[0].end) == (0, 0)
