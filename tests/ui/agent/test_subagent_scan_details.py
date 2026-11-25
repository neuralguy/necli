from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.application.workspace_context import use_working_dir
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.read import TOOL as READ_TOOL, read
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.subagent_overlays import TasksOverlay
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import (
    ExecutionLineCache,
    execution_lines,
    tool_activity,
)
from necli.interfaces.cli.ui.agent.subagent_view import (
    AgentOverlay,
    SubagentTracker,
    _full_argument_lines,
    _wrap_preserve,
)

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize(
    argnames=("tool_name", "arguments", "expected"),
    argvalues=[
        ("read", {"path": "module.py", "offset": 21, "limit": 5}, "module.py:22-26"),
        ("read", {"path": "module.py", "offset": "21", "limit": "5"}, "module.py:22-26"),
        ("read", {"path": "module.py", "offset": "0", "limit": "400"}, "module.py:1-400"),
        ("read", {"path": "module.py", "offset": 0, "limit": 5}, "module.py:1-5"),
        ("read", {"path": "module.py", "offset": "bad", "limit": "5"}, "module.py"),
        ("read", {"path": "module.py", "offset": "1", "limit": {"bad": 1}}, "module.py"),
        ("read", {"path": "module.py", "offset": None, "limit": None}, "module.py:1-1000"),
        ("read", {"path": "module.py"}, "module.py:1-1000"),
        ("grep", {"path": "src", "pattern": "class Worker"}, "class Worker -> src"),
        ("grep", {"path": None, "pattern": "Worker"}, "Worker -> ."),
        ("grep", {"path": "src", "pattern": None, "include": ["*.py", "*.toml"]}, "*.py, *.toml -> src"),
    ],
)
def test_scan_activity_includes_each_calls_parameters(tool_name, arguments, expected):
    """Keep the path and range or search expression in every activity title"""
    command, _ = tool_activity(call=ToolCall(command="", tool_name=tool_name, args=arguments))
    assert command == expected


@pytest.mark.parametrize(argnames="status", argvalues=["running", "done", "error"])
def test_consecutive_scan_calls_remain_separate_in_compact_logs(status):
    """Render each consecutive read and search without combining their history rows"""
    buffer = SubagentBuffer(index=0, prompt="Task")
    expected = ["first.py:2-4", "Worker -> src", "second.py:10-12"]

    for tool_name, command in zip(("read", "grep", "read"), expected, strict=True):
        buffer.on_tool_start(tool_name=tool_name, command=command)
        buffer.tool_events[-1].status = status

    lines = execution_lines(
        buffer=buffer, width=120, wrap_text=_wrap_preserve,
        argument_lines=_full_argument_lines,
    )
    assert len(lines[2:]) == 3
    assert [next(command for command in expected if command in line.plain) for line in lines[2:]] == expected


@pytest.mark.parametrize(argnames="width", argvalues=[20, 24, 28, 40, 80])
def test_scan_details_wrap_without_losing_paths_ranges_or_patterns(width):
    """Preserve all scan parameters even when the panel is narrow"""
    detail = "important_search_expression -> src/long_directory_name/example.py"
    buffer = SubagentBuffer(index=0, prompt="Task")
    buffer.on_tool_start(tool_name="grep", command=detail)
    lines = execution_lines(
        buffer=buffer, width=width, wrap_text=_wrap_preserve,
        argument_lines=_full_argument_lines,
    )[2:]
    content = "".join(line.plain.strip() for line in lines)
    assert detail.replace(" ", "") in content.replace(" ", "")


@pytest.mark.parametrize(argnames="content", argvalues=["one\ntwo\nthree\n", ""])
def test_read_result_range_reaches_live_and_archived_panels(tmp_path, content):
    """Carry actual read ranges through progress projection and archived task rendering"""
    path = tmp_path / "source.py"
    path.write_text(data=content, encoding="utf-8")
    call = ToolCall(command="", tool_name="read", args={"path": path.name, "offset": 0, "limit": 1000})
    buffer = SubagentBuffer(index=0, prompt="Task")
    projection = CliAgentProjection()
    projection.subagents["scan"] = (None, [buffer], set())
    projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_started", call=call))
    cache = ExecutionLineCache()
    cache.render(buffer=buffer, width=180, full=False, wrap_text=_wrap_preserve, argument_lines=_full_argument_lines)

    with use_working_dir(path=str(tmp_path)):
        result = read(call=call)

    assert result.status == "ok", result.output
    projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_finished", result=result))

    if content:
        expected = f"{path.name}:1-3"
    else:
        expected = f"{path.name}:0-0"

    assert buffer.tool_events[0].command == expected
    updated = cache.render(buffer=buffer, width=180, full=False, wrap_text=_wrap_preserve, argument_lines=_full_argument_lines)
    assert any(expected in line.plain for line in updated)
    search = ToolCall(command="", tool_name="grep", args={"path": "src", "pattern": "Worker"})
    projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_started", call=search))
    buffer.on_tool_done(output="No matches found")
    tracker = SubagentTracker(buffers=[buffer])
    live = AgentOverlay(tracker=tracker, buffer=buffer)
    live.shell = SimpleNamespace(overlay_budget=lambda: 22)
    console = Console(width=200, color_system=None)

    with console.capture() as captured:
        console.print(live.render(width=200))

    assert expected in captured.get()
    assert "Worker -> src" in captured.get()

    def render_execution(*, buffer, width, full):
        """Use the shared execution renderer for archived task content"""
        return execution_lines(
            buffer=buffer, width=width, full=full,
            wrap_text=_wrap_preserve, argument_lines=_full_argument_lines,
        )

    archived = TasksOverlay(
        session=SimpleNamespace(subagent_runs=[{"name": "Scan", "buffers": [buffer.to_dict()]}]),
        render_execution=render_execution,
    )
    archived.shell = SimpleNamespace(overlay_budget=lambda: 22)
    archived.render(width=200)
    assert [event.command for event in archived._buffer.tool_events] == [expected, "Worker -> src"]
    assert any(expected in line.plain for line in archived._lines)
    assert any("Worker -> src" in line.plain for line in archived._lines)


@pytest.mark.parametrize(argnames="offset", argvalues=["0", "bad"])
def test_read_string_arguments_survive_progress_until_schema_validation(tmp_path, offset):
    """Keep raw argument progress safe before centralized validation and file reading"""
    path = tmp_path / "source.py"
    path.write_text(data="one\ntwo\nthree\n", encoding="utf-8")
    call = ToolCall(command="", tool_name="read", args={"path": str(path), "offset": offset, "limit": "400"})
    buffer = SubagentBuffer(index=0, prompt="Task")
    projection = CliAgentProjection()
    projection.subagents["scan"] = (None, [buffer], set())
    projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_started", call=call))
    assert call.args == {"path": str(path), "offset": offset, "limit": "400"}
    normalized, error = validate_and_normalize(tool_name="read", args=call.args, descriptor=READ_TOOL.descriptor)

    if offset == "bad":
        assert error is not None
        assert buffer.tool_events[0].command == str(path)
    else:
        assert error is None
        assert normalized == {"path": str(path), "offset": 0, "limit": 400}
        call.args = normalized
        result = read(call=call)
        assert result.status == "ok"
        assert result.output == f"Read file {path}, lines 1-3:\n1: one\n2: two\n3: three"
        projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_finished", result=result))
        assert buffer.tool_events[0].command == f"{path}:1-3"


def test_failed_read_keeps_requested_range_and_error_reason(tmp_path):
    """Keep the requested location visible when reading a missing file fails"""
    path = tmp_path / "missing.py"
    call = ToolCall(command="", tool_name="read", args={"path": str(path), "offset": 8, "limit": 3})
    buffer = SubagentBuffer(index=0, prompt="Task")
    projection = CliAgentProjection()
    projection.subagents["scan"] = (None, [buffer], set())
    projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_started", call=call))
    result = read(call=call)
    assert result.status == "error"
    projection.emit(event=SubagentProgressEvent(run_id="scan", index=0, kind="tool_finished", result=result))
    assert buffer.tool_events[0].command == f"{path}:9-11"
    assert buffer.tool_events[0].output == f"File not found: {path}"
    assert buffer.tool_events[0].status == "error"
