"""Return the complete content of a previously truncated tool result

Functions:
    execute_expand_tool_result - Returns cached content for a validated result identifier
"""

from tools.runtime.models import ToolCall, ToolResult
from tools.runtime.result_cache import current_result_cache


def execute_expand_tool_result(call: ToolCall) -> ToolResult:
    """Return cached tool output for a validated result identifier"""
    result_id = call.args["id"]
    text = current_result_cache().get(result_id=result_id)
    if text is None:
        return ToolResult(
            name="expand_tool_result",
            status="error",
            output=(
                f"Tool result '{result_id}' was not found in the current cache. "
                "Run the source tool again"
            ),
            exit_code=1,
            command=call.command,
        )

    return ToolResult(
        name="expand_tool_result",
        status="ok",
        output=text,
        exit_code=0,
        command=call.command,
        full_content=True,
    )
