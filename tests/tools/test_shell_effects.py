import json
import sys

from necli.core.models.tools import ToolCall
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools import shell
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope

_OUTPUT_COMMAND = "[Console]::Write('foreground')" if sys.platform == "win32" else "printf foreground"
_MANAGED_COMMAND = "[Console]::Write('managed')" if sys.platform == "win32" else "printf managed"
_SUCCESS_COMMAND = "exit 0" if sys.platform == "win32" else "true"


def test_foreground_shell_reports_started_process(tmp_path):
    """Check a real foreground process returns its process effect"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    result = shell.execute_shell(
        call=ToolCall(
            command=_OUTPUT_COMMAND, args={"command": _OUTPUT_COMMAND, "background": False}
        ),
        background=supervisor,
        working_directory=tmp_path,
        cancel_source=None,
        foreground_timeout_seconds=60,
    )
    supervisor.close()

    assert result.status == "ok"
    assert result.output == "foreground"
    assert result.result_kind == "process"
    assert len(result.effects) == 1
    assert result.effects[0].kind == "process"
    assert result.effects[0].resource.isdigit()
    assert result.data == {}


def test_shell_rejects_file_writes_without_executing_them(tmp_path):
    """Check shell file-write forms are rejected before process startup"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    if sys.platform == "win32":
        commands = (
            "Set-Content blocked.txt content",
            '"content" | Out-File blocked.txt',
            '"content" | Add-Content blocked.txt',
        )
    else:
        commands = (
            "cat <<EOF > blocked.txt\\ncontent\\nEOF",
            "cat > blocked.txt",
            "printf content | tee blocked.txt",
            "printf content && tee -a blocked.txt",
            "printf content; tee blocked.txt",
        )

    for command in commands:
        result = shell.execute_shell(
            call=ToolCall(command=command, args={"command": command, "background": False}),
            background=supervisor,
            working_directory=tmp_path,
            cancel_source=None,
            foreground_timeout_seconds=60,
        )

        assert result.status == "error"
        assert result.effects == ()

    supervisor.close()
    assert not (tmp_path / "blocked.txt").exists()


def test_foreground_shell_binds_explicit_cancellation(tmp_path):
    """Execute a hidden managed process with an explicitly owned cancellation source"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    cancellation = CancellationScope(processes=supervisor)
    tool = shell.ShellTool(background=supervisor, foreground_timeout_seconds=60)

    try:
        result = tool.execute(
            call=ToolCall(
                command=_MANAGED_COMMAND,
                tool_name="shell",
                args={"command": _MANAGED_COMMAND, "background": False},
            ),
            working_directory=tmp_path,
            cancel_source=cancellation,
        )
        cancellation.cancel()

        assert result.status == "ok"
        assert result.output == "managed"
        assert result.effects[0].kind == "process"
        assert supervisor.drain() == []
        assert not supervisor.running()
    finally:
        supervisor.close()


def test_background_shell_reports_supervisor_task_id(tmp_path):
    """Check a real managed background process returns its supervisor task identifier"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    result = shell.execute_shell(
        call=ToolCall(command=_SUCCESS_COMMAND, args={"command": _SUCCESS_COMMAND, "background": True}),
        background=supervisor,
        working_directory=tmp_path,
        cancel_source=None,
        foreground_timeout_seconds=60,
    )
    supervisor.close()
    payload = json.loads(result.output)

    assert result.status == "ok"
    assert payload == {"task_id": result.data["background_task_id"], "status": "running"}
    assert result.effects[0].kind == "process"
    assert result.effects[0].resource == result.data["background_task_id"]
