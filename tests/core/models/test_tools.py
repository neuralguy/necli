from necli.core.models.tools import ToolResult


def test_tool_result_serialization() -> None:
    """Check result serialization"""

    result = ToolResult(name="shell", status="ok", output="done", full_content=True)

    assert result.to_dict() == {
        "name": "shell",
        "status": "ok",
        "output": "done",
        "exit_code": 0,
        "command": "",
        "full_content": True,
    }
