"""Ask the user poll questions through the interactive UI

Functions:
    execute_poll - Runs validated poll steps and formats answers for the agent
"""

from tools.runtime.models import ToolCall, ToolResult
from ui.poll import run_poll_sync


def execute_poll(call: ToolCall) -> ToolResult:
    """Run validated poll steps and format answers for the agent"""
    formatted_answers = []
    for result in run_poll_sync(steps=call.args["steps"]):
        formatted_answers.append(f"Q: {result['question']}\nA: {result['answer']}")

    return ToolResult(
        name="poll",
        status="ok",
        output="\n\n".join(formatted_answers),
        exit_code=0,
        command="poll",
    )
