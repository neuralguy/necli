from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.result_cache import ResultCachePort
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def execute_expand_tool_result(*, call: ToolCall, cache: ResultCachePort) -> ToolResult:
    """Return cached tool output for a validated result identifier"""
    result_id = call.args["id"]
    text = cache.get(result_id=result_id)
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
            result_kind="text",
        )

    return ToolResult(
        name="expand_tool_result",
        status="ok",
        output=text,
        exit_code=0,
        command=call.command,
        full_content=True,
        effects=(
            ResourceEffect(kind="read", resource=result_id, metadata={"resource_type": "cache"}),
        ),
    )


class ExpandResultTool:
    """Read full outputs from the injected run cache"""

    def __init__(self, *, cache: ResultCachePort) -> None:
        """Store the run-owned cache"""
        self.cache = cache

    def execute(self, *, call: ToolCall) -> ToolResult:
        """Return the requested full cached content"""
        return execute_expand_tool_result(call=call, cache=self.cache)


def execute_unbound_expand_result(*, call: ToolCall) -> ToolResult:
    """Reject execution without an injected cache"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires an injected cache")


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the cached result lookup for permission review"""
    return PermissionRequest(
        risk=RiskAssessment(
            level="read_only", facts=("Reads a tool result from the current cache",)
        ),
        operation="expand_tool_result",
        resources=(call.args["id"],),
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="expand_tool_result",
        description='Returns the full text of a previously truncated tool output. Use when you see the marker \'expand via call expand_tool_result {"id": "..."}\' in a result and need the full text',
        input_schema={
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Identifier from the truncation marker",
                }
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}),
            scheduling="parallel_safe",
            stream_phase="inline",
            read_only=True,
            allowed_roles=frozenset({"implementer"}),
        ),
        category="context",
    ),
    handler=execute_unbound_expand_result,
    permission_assessor=assess_permission,
)
