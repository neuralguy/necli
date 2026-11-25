import ast
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from necli.application.agent.subagents.control import SubagentControl
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer, ToolEvent


def test_read_model_imports_without_ui_dependencies() -> None:
    """Check that importing the model does not load Rich or shell modules"""
    module_path = (
        Path(__file__).parents[3]
        / "src"
        / "necli"
        / "interfaces"
        / "cli"
        / "ui"
        / "agent"
        / "subagent_read_model.py"
    )
    tree = ast.parse(module_path.read_text())
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not any(
        name.startswith(
            (
                "rich",
                "necli.interfaces.cli.ui.shell",
                "necli.application.agent.subagents.control",
                "necli.infrastructure.tools.runtime.cancellation",
                "background",
                "config",
            )
        )
        for name in imported
    )


def test_read_model_preserves_state_across_archive_recovery() -> None:
    """Check serialized execution and usage state survives archive recovery"""
    buffer = SubagentBuffer(index=2, prompt="task", model_label="model", phase="build")
    assert buffer.control is None
    assert buffer.request_cancel() is False
    buffer.on_start()
    buffer.on_chunk(text="partial")
    buffer.on_iteration(n=1)
    buffer.on_usage({"input_tokens": 4, "output_tokens": 3, "cache_read_input_tokens": 2})
    buffer.on_tool_start(tool_name="search", command="original", args={"path": "file.py"})
    buffer.on_tool_done(elapsed=0.5, output="result")
    buffer.on_done(response="complete")

    restored = SubagentBuffer.from_dict(data=buffer.to_dict())

    assert restored.status == "done"
    assert restored.tool_calls == 1
    assert restored.response_history == {0: "partial"}
    assert restored.streaming_text == "complete"
    assert restored.tool_events == [
        ToolEvent(
            tool_name="search",
            command="original",
            iteration=1,
            output="result",
            full_output="result",
            arguments={"path": "file.py"},
            status="done",
            elapsed=0.5,
        )
    ]
    assert (
        restored.input_tokens,
        restored.output_tokens,
        restored.total_tokens,
        restored.cache_read_tokens,
    ) == (4, 3, 7, 2)


def test_read_model_restores_call_count_from_legacy_archive() -> None:
    """Recover the available call count when an archive predates the counter"""
    restored = SubagentBuffer.from_dict(data={
        "index": 0,
        "prompt": "task",
        "tool_events": [{"tool_name": "read", "command": "file.py"}] * 125,
    })

    assert restored.tool_calls == 125
    assert len(restored.tool_events) == 120


def test_read_model_mutations_notify_and_cancel() -> None:
    """Check event revision callbacks and runtime cancellation binding"""
    control = SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None))
    buffer = SubagentBuffer(index=0, prompt="task", control=control)
    changes = []
    buffer.bind_change(callback=lambda: changes.append(buffer.revision))
    buffer.bind_cancel(callback=lambda in_tool_thread: None)
    buffer.on_queued()
    buffer.on_start()
    buffer.on_chunk(text="text")
    buffer.on_tool_start(tool_name="shell", command="run")
    buffer.on_tool_done(error=True, output="failure")

    assert buffer.control is control
    assert buffer.request_cancel()
    assert buffer.status == "stopping"
    assert control.cancel_requested
    assert changes == list(range(1, 7))
    assert buffer.tool_events[-1].status == "error"

    result = subprocess.run(
        args=[
            sys.executable,
            "-c",
            "import necli.interfaces.cli.ui.agent.subagent_read_model, sys; assert 'rich' not in sys.modules; assert 'ui.shell' not in sys.modules; assert 'config' not in sys.modules; assert 'necli.infrastructure.tools.runtime.cancellation' not in sys.modules; assert 'background' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
