from necli.application.planning.service import PlanService, plan_command_from_args
from necli.core.models.agent_events import PlanUpdated
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.events import EventSink
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the plan operation for permission review"""
    return PermissionRequest(
        risk=RiskAssessment(level="tool", facts=(f"Plan action: {call.args['action']}",)),
        operation="plan",
        parameters={"action": call.args["action"]},
    )


class PlanTool:
    """Execute planning through explicitly injected run state"""

    def __init__(self, *, service: PlanService, event_sink: EventSink):
        """Store the run-owned service and event sink"""
        self.service = service
        self.event_sink = event_sink

    def execute(self, call: ToolCall) -> ToolResult:
        """Apply one validated command and publish its outcome"""
        outcome = self.service.apply(command=plan_command_from_args(args=call.args))

        if not outcome.changed:
            return ToolResult(name=call.tool_name, status="error", output=outcome.message, exit_code=1, command=call.command)

        self.event_sink.emit(event=PlanUpdated(plan=outcome.plan, action=outcome.action, focus_index=outcome.focus_index))
        rendered_plan = outcome.plan.render_for_context()
        output = outcome.message

        if rendered_plan:
            output = f"{output}\n{rendered_plan}"

        return ToolResult(name=call.tool_name, status="ok", output=output, command=call.command, result_kind="plan", effects=(ResourceEffect(kind="modify", resource="agent plan", metadata={"resource_type": "plan"}),))


def execute_unbound_plan(call: ToolCall) -> ToolResult:
    """Reject execution without a composed run-owned service"""
    return ToolResult(name=call.tool_name, status="error", output="Plan commands require a run-owned plan service", exit_code=1, command=call.command)


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="plan",
        description="Create or update a task plan and track progress",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "update", "add_step", "remove_step"]},
                "goal": {"type": "string", "minLength": 1, "description": "Required for create. State the goal on one line"},
                "steps": {"type": "array", "minItems": 3, "items": {"type": "object", "properties": {"title": {"type": "string", "description": "Concrete step"}, "status": {"type": "string", "enum": ["pending", "in_progress", "done", "skipped"]}}, "required": ["title"], "additionalProperties": False}, "description": "Required for create, with at least three concrete steps"},
                "index": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1}], "description": "1-based index. Required for remove_step, optional for add_step, and may be a list only for update"},
                "title": {"type": "string", "minLength": 1, "description": "Required for add_step. In update, selects a step by title"},
                "status": {"type": "string", "enum": ["pending", "in_progress", "done", "skipped"], "description": "New step status. Update requires status or updates"},
                "updates": {"type": "array", "items": {"type": "object", "properties": {"index": {"type": "integer", "minimum": 1, "description": "1-based step index"}, "title": {"type": "string", "minLength": 1, "description": "Step title"}, "status": {"type": "string", "enum": ["pending", "in_progress", "done", "skipped"], "description": "New status"}}, "required": ["status"], "anyOf": [{"required": ["index"]}, {"required": ["title"]}], "additionalProperties": False}, "description": "Batch update. Each change needs an index or a title"},
            },
            "required": ["action"],
            "additionalProperties": False,
            "allOf": [
                {"if": {"properties": {"action": {"const": "create"}}}, "then": {"required": ["goal", "steps"]}},
                {"if": {"properties": {"action": {"const": "update"}}}, "then": {"anyOf": [{"required": ["status"]}, {"required": ["updates"]}]}},
                {"if": {"properties": {"action": {"const": "add_step"}}}, "then": {"required": ["title"], "properties": {"index": {"type": "integer", "minimum": 1}}}},
                {"if": {"properties": {"action": {"const": "remove_step"}}}, "then": {"required": ["index"], "properties": {"index": {"type": "integer", "minimum": 1}}}},
            ],
        },
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="after_stream", always_enabled=True),
        category="planning",
        result_kind="plan",
    ),
    handler=execute_unbound_plan,
    permission_assessor=assess_permission,
)
