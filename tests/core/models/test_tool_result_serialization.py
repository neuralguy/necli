from necli.core.models.tools import ToolResult


def test_tool_result_serializes_required_model_message_fields() -> None:
    result = ToolResult("shell", "ok", "done", 3, "command")
    assert result.to_dict() == {
        "name": "shell",
        "status": "ok",
        "output": "done",
        "exit_code": 3,
        "command": "command",
    }
