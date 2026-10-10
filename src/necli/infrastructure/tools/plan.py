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
            return ToolResult(
                name=call.tool_name,
                status="error",
                output=outcome.message,
                exit_code=1,
                command=call.command,
            )

        self.event_sink.emit(
            event=PlanUpdated(
                plan=outcome.plan, action=outcome.action, focus_index=outcome.focus_index
            )
        )
        rendered_plan = outcome.plan.render_for_context()
        output = outcome.message

        if rendered_plan:
            output = f"{output}\n\n{rendered_plan}"

        return ToolResult(
            name=call.tool_name,
            status="ok",
            output=output,
            command=call.command,
            result_kind="plan",
            effects=(
                ResourceEffect(
                    kind="modify", resource="agent plan", metadata={"resource_type": "plan"}
                ),
            ),
        )


def execute_unbound_plan(call: ToolCall) -> ToolResult:
    """Reject execution without a composed run-owned service"""
    return ToolResult(
        name=call.tool_name,
        status="error",
        output="Plan commands require a run-owned plan service",
        exit_code=1,
        command=call.command,
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="plan",
        description="Use only when the task is genuinely multi-step. For unfamiliar code, inspect first and base the plan on evidence. Do not create a plan for a simple task. Each step should state what will change and how it will be done, including exact paths when known. Do not force a fixed number of steps; use only as many as the task needs.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "update", "add_step", "remove_step"],
                },
                "goal": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Single line — the goal of the entire task (for create)",
                },
                "steps": {
                    "type": "array",
                    "minItems": 3,
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "description": "Concrete step"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "done", "skipped"],
                            },
                        },
                        "required": ["title"],
                        "additionalProperties": False,
                    },
                    "description": "Full list of concrete outcome-level steps for create",
                },
                "index": {
                    "oneOf": [
                        {"type": "integer", "minimum": 1},
                        {
                            "type": "array",
                            "items": {"type": "integer", "minimum": 1},
                            "minItems": 1,
                        },
                    ],
                    "description": "1-based step index/list for update. Single index also selects remove_step position",
                },
                "title": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Step title: for add_step or finding a step in update",
                },
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "done", "skipped"],
                    "description": "New step status (for update/add_step)",
                },
                "updates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "index": {
                                "type": "integer",
                                "minimum": 1,
                                "description": "1-based step index",
                            },
                            "title": {
                                "type": "string",
                                "minLength": 1,
                                "description": "Step title",
                            },
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "done", "skipped"],
                                "description": "New status",
                            },
                        },
                        "required": ["status"],
                        "anyOf": [{"required": ["index"]}, {"required": ["title"]}],
                        "additionalProperties": False,
                    },
                    "description": "List of changes for batch update",
                },
            },
            "required": ["action"],
            "allOf": [
                {
                    "if": {"properties": {"action": {"const": "create"}}},
                    "then": {"required": ["goal", "steps"]},
                },
                {
                    "if": {"properties": {"action": {"const": "update"}}},
                    "then": {"anyOf": [{"required": ["status"]}, {"required": ["updates"]}]},
                },
                {
                    "if": {"properties": {"action": {"const": "add_step"}}},
                    "then": {
                        "required": ["title"],
                        "properties": {"index": {"type": "integer", "minimum": 1}},
                        "additionalProperties": False,
                    },
                },
                {
                    "if": {"properties": {"action": {"const": "remove_step"}}},
                    "then": {
                        "required": ["index"],
                        "properties": {"index": {"type": "integer", "minimum": 1}},
                        "additionalProperties": False,
                    },
                },
            ],
        },
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode),
            scheduling="serial",
            stream_phase="after_stream",
            always_enabled=True,
        ),
        category="planning",
        result_kind="plan",
    ),
    handler=execute_unbound_plan,
    permission_assessor=assess_permission,
)
