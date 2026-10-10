from necli.application.skills.service import SkillService
from necli.core.models.effects import ContextRetention, ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


class SkillTool:
    """Load instructions through an explicitly owned skill service"""

    def __init__(self, *, skill_service: SkillService) -> None:
        """Store the application skill service"""
        self.skill_service = skill_service

    def execute(self, *, call: ToolCall) -> ToolResult:
        """Return skill instructions or neutral lookup failure data"""
        name = call.args["name"]
        skill = self.skill_service.load(name=name)

        if skill is None:
            available = [skill.name for skill in self.skill_service.list()]
            return ToolResult(
                name=call.tool_name,
                status="error",
                command=call.command,
                output=f"Skill '{name}' not found",
                exit_code=1,
                data={"code": "skill.not_found", "name": name, "available": available},
            )

        return ToolResult(
            name=call.tool_name,
            status="ok",
            command=call.command,
            output=skill.body,
            exit_code=0,
            result_kind="instructions",
            data={"code": "skill.loaded", "name": skill.name},
            effects=(
                ResourceEffect(kind="read", resource=name, metadata={"resource_type": "skill"}),
            ),
        )


def execute_unbound_skill(*, call: ToolCall) -> ToolResult:
    """Reject execution without an injected skill service"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires an injected skill service")


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the requested skill lookup for permission review"""
    return PermissionRequest(
        risk=RiskAssessment(
            level="read_only", facts=("Loads instructions from the skill catalog",)
        ),
        operation="skill",
        resources=(call.args["name"],),
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="skill",
        description="Load a skill",
        input_schema={
            "type": "object",
            "properties": {"name": {"type": "string", "minLength": 1, "pattern": r"^\S(?:.*\S)?$"}},
            "required": ["name"],
        },
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode),
            scheduling="serial",
            stream_phase="after_stream",
            context_retention=ContextRetention.EPHEMERAL,
        ),
        category="context",
        result_kind="instructions",
    ),
    handler=execute_unbound_skill,
    permission_assessor=assess_permission,
)
