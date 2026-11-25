from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def execute_finish(*, call: ToolCall) -> ToolResult:
    """Return the final text for the current agent turn"""
    return ToolResult(name="finish", status="ok", output=call.args["text"], command=call.command, full_content=True)


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the turn completion without external resource access"""
    return PermissionRequest(risk=RiskAssessment(level="read_only", facts=("Ends the current turn",)), operation=call.tool_name, resources=())


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="finish",
        description="End the current turn with text shown to the user. Call when the task is complete or when yielding to pending subagents or background commands. Ordinary assistant text does not end the turn",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Final answer or waiting message shown to the user"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="after_stream", read_only=True, allowed_roles=frozenset({"scout", "implement", "verify", "merge"}), always_enabled=True),
        category="control",
    ),
    handler=execute_finish,
    permission_assessor=assess_permission,
    permission_required=False,
)
