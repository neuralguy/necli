from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


async def execute_unbound(*, call: ToolCall) -> ToolResult:
    """Reject compression without a run-owned history service"""
    return ToolResult(name=call.tool_name, status="error", output="History compression is unavailable for this run", exit_code=1, command=call.command)


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe a conversation-only maintenance operation"""
    return PermissionRequest(risk=RiskAssessment(level="read_only"), operation=call.tool_name)


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="compress_history",
        description="Replace active conversation history with your own continuation summary, then continue the current task. Preserve the user's goal and constraints, decisions, completed changes, verification results, pending work, and paths or references needed to continue. Use between completed major stages of long work when context has grown large, not after small actions. Call separately from other tools",
        input_schema={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "minLength": 1,
                    "pattern": r"\S",
                    "description": "Complete continuation context replacing the active conversation",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}), scheduling="serial", stream_phase="after_stream"),
        category="control",
    ),
    handler=execute_unbound,
    permission_assessor=assess_permission,
    permission_required=False,
)
