from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize(
    ("tool_name", "args", "status", "result_output"),
    [
        ("shell", {"command": "git status --short"}, "ok", "(no output)"),
        ("shell", {"command": "command"}, "ok", "first\nsecond"),
        ("grep", {"pattern": "needle"}, "ok", "60 result(s) in 15 file(s)"),
        ("read", {"path": "sample.py"}, "ok", "[sample.py · py · 2 lines]\ntext"),
        ("web_search", {"queries": ["first", "second"]}, "ok", "results"),
        ("fresh_lookup", {}, "error", "first\nsecond"),
    ],
)
def test_result_prefix_alignment_and_style(
    monkeypatch, tool_name: str, args: dict, status: str, result_output: str, expanded: bool,
) -> None:
    """Render tool results with aligned nonitalic prefixes and one following space"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()
    result = ToolResult(name=tool_name, status=status, output=result_output)

    if tool_name == "read":
        result.data = {"path": "sample.py", "line_count": 2}

    with use_cli_projection(projection=projection):
        tool_view.set_expanded_preview(active=expanded)
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name=tool_name, args=args),
            result=result,
        )

    console = Console(file=StringIO(), width=160)
    segments = list(console.render(renderable=rendered[0]))
    output = "".join(segment.text for segment in segments)
    rows = output.splitlines()
    assert rows[1].startswith("  ⎿ ")
    assert not rows[1].startswith("  ⎿  ")
    assert "├─" not in output
    assert "└─" not in output

    for segment in segments:
        if "⎿" in segment.text:
            assert segment.style is not None
            assert segment.style.italic is not True


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize(
    ("content", "expected_lines"),
    [
        ("first\n\n\nlast\n", ["first", "", "", "last"]),
        ("\nfirst\n", ["", "first"]),
        ("first\n\n", ["first", ""]),
        ("\n", [""]),
    ],
)
def test_create_file_preview_preserves_blank_lines(monkeypatch, expanded, content, expected_lines):
    """Preserve actual blank source rows and their line numbers in both preview modes"""
    monkeypatch.setattr(tool_view, "_preview_limit", lambda: 20)
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.set_expanded_preview(active=expanded)
        preview = tool_view._compact_preview_content(
            tool_name="create_file",
            args={"path": "example.py", "content": content},
            result=ToolResult(name="create_file", status="ok", output="Created"),
        )

    assert preview is not None
    assert len(preview) == len(expected_lines) + 1

    for index, (row, text) in enumerate(zip(preview[1:], expected_lines, strict=True), start=1):
        rendered = "".join(segment.text for segment in row.segments)
        assert rendered.startswith(f"      {index} ")
        assert text in rendered


def test_shell_failure_preserves_full_error_in_store_and_compact_summary(monkeypatch):
    """Retain full diagnostic text while showing the first line in compact output"""
    rendered = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name="shell", args={"command": "pytest -q"}),
            result=ToolResult(name="shell", status="error", exit_code=1, output="stdout\n[stderr]\nFAILED test_cancel\n2 failed", elapsed=0.1),
        )

    output = StringIO()
    Console(file=output, width=80).print(rendered[0])
    assert "exit 1" in output.getvalue()
    assert "  ⎿ stdout" in output.getvalue()
    assert "FAILED test_cancel" not in output.getvalue()
    assert projection.render_store.items[0].payload["result"]["output"] == "stdout\n[stderr]\nFAILED test_cancel\n2 failed"


def test_show_command_stores_subtitle_and_renders_skipped(monkeypatch):
    """Verify command rendering preserves its subtitle and skipped status"""
    rendered = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_command(cmd="echo result", subtitle="Skipped by user")

    output = StringIO()
    Console(file=output, width=80).print(rendered[0])

    assert projection.render_store.items[0].payload["subtitle"] == "Skipped by user"
    assert "skipped" in output.getvalue()


def test_show_tool_combined_stores_subtitle(monkeypatch):
    """Verify compact tool rendering preserves the subtitle in its stored event"""
    monkeypatch.setattr(tool_view, "print_block", lambda renderable: None)
    projection = CliAgentProjection()
    call = ToolCall(command="echo result", args={"command": "echo result"})
    result = ToolResult(name="shell", status="ok", output="result", command="echo result")

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(call=call, result=result, subtitle="Shell")

    assert projection.render_store.items[0].payload["subtitle"] == "Shell"


@pytest.mark.parametrize("tool_name", ["fresh_lookup"])
@pytest.mark.parametrize("status", ["ok", "error"])
def test_tool_summary_spacing(monkeypatch, tool_name: str, status: str) -> None:
    """Render tool summaries with compact spacing for success and failure"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name=tool_name, args={}),
            result=ToolResult(name=tool_name, status=status, output="Plan updated"),
        )

    output = StringIO()

    for renderable in rendered:
        Console(file=output, width=80).print(renderable)

    assert "  ⎿ Plan updated" in output.getvalue().splitlines()


@pytest.mark.parametrize("status", ["ok", "error"])
def test_subagent_tool_block_shows_role_and_label(monkeypatch, status: str) -> None:
    """Render delegation with its label instead of its prompt and preserve failure details"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()
    label = "Inspect compression"
    description = "Разведка в проекте /home/timon/Programming/MyProjects/poligon/scout-helper/1/with"
    result = ToolResult(
        name="subagent",
        status=status,
        output="Started subagent run agent in background",
    )

    if status == "error":
        result.output = "Delegation failed"

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(
                command="",
                tool_name="subagent",
                args={
                    "role": "scout",
                    "label": label,
                    "prompt": f"\n{description}\n\nЗадача, которую предстоит реализовать",
                },
            ),
            result=result,
        )

    output = StringIO()

    for renderable in rendered:
        Console(file=output, width=160).print(renderable)

    text = output.getvalue()
    assert len(rendered) == 1
    assert "Subagent(scout)" in text
    assert "↑" in text and "↓" in text
    assert "Started subagent" not in text
    assert "Задача, которую предстоит реализовать" not in text
    assert description not in text

    if status == "ok":
        assert text.count(label) == 1
        assert f"  ⎿ {label}" in text.splitlines()
    else:
        assert "  ⎿ Delegation failed" in text.splitlines()
        assert label not in text


@pytest.mark.parametrize("status", ["ok", "error"])
def test_plan_tool_result_omits_static_block(monkeypatch, status: str) -> None:
    """Omit plan result blocks and their static render events"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="plan", tool_name="plan", args={"action": "update"}),
            result=ToolResult(name="plan", status=status, output="Plan updated"),
        )

    assert not rendered
    assert not projection.render_store.items


@pytest.mark.parametrize("skipped", [False, True])
def test_plan_tool_command_omits_static_block(monkeypatch, skipped: bool) -> None:
    """Omit plan command blocks including skipped calls"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_command(
            cmd="plan", tool_name="plan", args={"action": "update"}, skipped=skipped,
        )

    assert not rendered
    assert not projection.render_store.items


def test_unknown_tool_renders_without_process_wide_registry(monkeypatch) -> None:
    """Render an unknown tool without relying on a global registry binding"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    call = ToolCall(command="lookup", tool_name="fresh_lookup", args={})
    result = ToolResult(
        name="fresh_lookup", status="ok", output="generic-render-marker", command="lookup"
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        label, _ = tool_view.tool_display(tool_name="fresh_lookup")
        tool_view.show_tool_combined(call=call, result=result)

    output = StringIO()

    for renderable in rendered:
        Console(file=output, width=80).print(renderable)

    assert label == "● Fresh Lookup"
    assert "Fresh Lookup" in output.getvalue()
    assert "generic-render-marker" in output.getvalue()


def test_rendering_dependencies_remain_scoped_to_the_active_shell_and_run():
    """Two concurrent projections do not borrow localization or counters."""
    from types import SimpleNamespace

    from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
    from necli.interfaces.cli.ui.dependencies import UiDependencies
    from necli.interfaces.shared.localization import Localization

    def scoped(language, tokens):
        settings = SimpleNamespace(
            get=lambda *, key, default=None: language if key == "language" else default
        )
        ui = UiDependencies(
            settings=settings,
            localization=Localization(settings=settings),
            display=SimpleNamespace(),
        )
        projection = CliAgentProjection()
        projection.context = SimpleNamespace(
            token_counter=SimpleNamespace(count=lambda **kwargs: tokens)
        )
        return SimpleNamespace(ui=ui), projection

    first_shell, first_projection = scoped("en", 11)
    second_shell, second_projection = scoped("ru", 29)
    first_token = bind_shell(shell=first_shell)
    try:
        with use_cli_projection(projection=first_projection):
            first_ui, first_counter = tool_view._render_dependencies()
            assert first_counter.count(text="something") == 11
            second_token = bind_shell(shell=second_shell)
            try:
                with use_cli_projection(projection=second_projection):
                    second_ui, second_counter = tool_view._render_dependencies()
                    assert second_counter.count(text="something") == 29
                    assert second_ui.localization.get_lang() == "ru"
            finally:
                reset_shell(token=second_token)
            assert tool_view._render_dependencies()[0] is first_ui
            assert first_ui.localization.get_lang() == "en"
            assert first_counter.count(text="something") == 11
    finally:
        reset_shell(token=first_token)


def test_tool_result_rendering_without_optional_tokenizer(monkeypatch):
    """Optional tokenizer must not crash an otherwise successful tool render."""
    assert tool_view._RenderTokenCounter().count(text="hello") == 2
    captured = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: captured.append(renderable))
    projection = CliAgentProjection()
    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="echo hello", tool_name="shell", args={"command": "echo hello"}),
            result=ToolResult(name="shell", status="ok", output="hello", command="echo hello"),
        )
    assert captured
    assert projection.render_store.items[0].payload["result"]["output"] == "hello"
