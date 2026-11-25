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
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.result_cache import ResultCache


@pytest.mark.parametrize("offset,limit", [(0, 1000), (1, 3), (6, 1000)])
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
    start = offset + 1
    end = min(offset + limit, len(lines))

    if offset == 0 and end == len(lines):
        header = f"Read file {path}, lines {start}-{end}:"
    else:
        header = f"Read file {path}, lines {start}-{end} of {len(lines)}:"

    expected = f"{header}\n" + "\n".join(
        f"{index}: {lines[index - 1]}" for index in range(start, end + 1)
    )

    assert result.status == "ok"
    assert result.output == expected
    assert result.data["line_count"] == end - offset
    assert (result.effects[0].start, result.effects[0].end) == (start, end)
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
@pytest.mark.parametrize("offset,limit", [(0, 1000), (150, 5), (299, 1000)])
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
    start = offset + 1
    end = min(offset + limit, len(extracted))
    expected_body = "\n".join(
        f"{index}: {extracted[index - 1]}" for index in range(start, end + 1)
    )

    assert result.status == "ok"
    assert result.output.split("\n", 1)[1] == expected_body
    assert result.data["line_count"] == end - offset
    assert (result.effects[0].start, result.effects[0].end) == (start, end)


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("offset", [1, 2])
def test_read_reports_out_of_bounds_offset(tmp_path: Path, directory: bool, offset: int) -> None:
    """Reject offsets past the available file lines or directory entries"""
    path = tmp_path / "source"

    if directory:
        path.mkdir()
        (path / "entry").touch()
    else:
        path.write_text(data="one line", encoding="utf-8")

    result = TOOL.handler(
        call=ToolCall(
            command="read", tool_name="read", args={"path": str(path), "offset": offset, "limit": 1}
        )
    )
    assert result.status == "error"
    assert result.exit_code == 1
    assert result.output.endswith(f"Line offset {offset} is out of bounds for 1 lines")


@pytest.mark.parametrize(
    "offset,limit,expected_output,expected_range,full_content",
    [
        (0, 1, "elements 1-1 of 3:\n1: a.txt", (1, 1), False),
        (1, 1, "elements 2-2 of 3:\n2: b/", (2, 2), False),
        (2, 1, "elements 3-3 of 3:\n3: c.txt", (3, 3), False),
        (0, 1000, "3 elements:\na.txt\nb/\nc.txt", (1, 3), True),
    ],
)
def test_directory_pagination_returns_sorted_requested_entries(
    tmp_path: Path,
    offset: int,
    limit: int,
    expected_output: str,
    expected_range: tuple[int, int],
    full_content: bool,
) -> None:
    """Apply the same line interval to sorted directory entries"""
    (tmp_path / "c.txt").touch()
    (tmp_path / "a.txt").touch()
    (tmp_path / "b").mkdir()
    result = TOOL.handler(
        call=ToolCall(
            command="read", tool_name="read", args={"path": str(tmp_path), "offset": offset, "limit": limit}
        )
    )
    assert result.status == "ok"
    assert result.output == f"Read directory {tmp_path}, {expected_output}"
    assert result.data["line_count"] == expected_range[1] - expected_range[0] + 1
    assert (result.effects[0].start, result.effects[0].end) == expected_range
    assert result.full_content is full_content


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
            command="read", tool_name="read", args={"path": str(path), "offset": 0, "limit": 1000}
        )
    )
    assert result.status == "ok"

    if directory:
        assert result.output == f"Read directory {path}, 0 elements:"
    else:
        assert result.output == f"Read file {path}, 0 lines:"
    assert result.data["line_count"] == 0
    assert (result.effects[0].start, result.effects[0].end) == (0, 0)


@pytest.mark.parametrize("offset_args", [{}, {"offset": None}, {"offset": 0}, {"offset": "0"}])
def test_read_defaults_to_first_line_through_schema(tmp_path: Path, offset_args: dict) -> None:
    """Normalize omitted and explicit zero offsets before reading the first source line"""
    path = tmp_path / "source.txt"
    path.write_text(data="first\nsecond\n", encoding="utf-8")
    args, error = validate_and_normalize(
        tool_name="read", args={"path": str(path), **offset_args}, descriptor=TOOL.descriptor
    )
    assert error is None
    assert args == {"path": str(path), "offset": 0, "limit": 1000}
    result = TOOL.handler(call=ToolCall(command="read", tool_name="read", args=args))
    assert result.status == "ok"
    assert result.output == f"Read file {path}, lines 1-2:\n1: first\n2: second"
    assert result.full_content is True


def test_read_schema_rejects_negative_offset(tmp_path: Path) -> None:
    """Reject negative offsets at the shared schema validation boundary"""
    args, error = validate_and_normalize(
        tool_name="read",
        args={"path": str(tmp_path), "offset": -1},
        descriptor=TOOL.descriptor,
    )
    assert args["offset"] == -1
    assert error is not None
    assert "$.offset" in error
    assert "minimum" in error
