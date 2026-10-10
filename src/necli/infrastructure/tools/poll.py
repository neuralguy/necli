from necli.core.models.interaction import PollRequest, PollStep
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.interaction import UserInteractionPort
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


class PollTool:
    """Build poll requests and format answers returned by an interaction port"""

    def __init__(self, *, interaction_port: UserInteractionPort) -> None:
        """Store the interface-owned interaction port"""
        self.interaction_port = interaction_port

    async def execute(self, *, call: ToolCall) -> ToolResult:
        """Run the requested poll and format its answers"""
        request = PollRequest(
            steps=tuple(
                PollStep(
                    question=step["question"],
                    options=tuple(step["options"]),
                    multiple=step.get("multiple", False),
                )
                for step in call.args["steps"]
            )
        )
        answers = await self.interaction_port.poll(request=request)
        output = "\n\n".join(
            f"Q: {answer.question}\nA: {', '.join(answer.selections)}" for answer in answers
        )
        return ToolResult(
            name="poll",
            status="ok",
            output=output,
            exit_code=0,
            command=call.command,
            result_kind="interaction",
        )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the user interaction requested by a poll"""
    return PermissionRequest(
        risk=RiskAssessment(level="tool", facts=("Requests user input",)),
        operation="poll",
        parameters=call.args,
    )


async def execute_unbound_poll(*, call: ToolCall) -> ToolResult:
    """Report the absence of a composed user interaction port"""
    return ToolResult(
        name=call.tool_name,
        status="error",
        exit_code=1,
        command=call.command,
        output="Poll interaction is unsupported in this interface",
        result_kind="interaction",
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="poll",
        description=(
            "Ask the user one or more questions with options. "
            "Set multiple=true on a step to allow multiple selections. "
            "Use up to 10 steps with up to 4 options each. "
            "A step without user activity for 30 seconds is skipped with a live countdown, "
            "any user input dismisses the countdown"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string", "minLength": 1},
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "maxItems": 4,
                            },
                            "multiple": {"type": "boolean", "default": False},
                        },
                        "required": ["question", "options"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="after_stream"
        ),
        category="interaction",
        result_kind="interaction",
    ),
    handler=execute_unbound_poll,
    permission_assessor=assess_permission,
    permission_required=False,
)
