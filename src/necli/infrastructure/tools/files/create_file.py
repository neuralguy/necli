from necli.application.workspace_context import resolve_path
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.tools.files.permission import assess_write_paths
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.core.models.tools import ToolCall, ToolResult


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess the filesystem risk of creating or replacing a file"""
    path = call.args["path"]
    return PermissionRequest(
        risk=assess_write_paths(paths=(path,), facts=("Writes file content",)),
        operation="create_file",
        resources=(path,),
        parameters=call.args,
    )


def create_file(call: ToolCall) -> ToolResult:
    """Write validated text content to a new or existing workspace file"""
    path_string = call.args["path"]
    content = call.args["content"]
    path = resolve_path(path=path_string)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists()

        if existed:
            atomic_write_text(path=path, text=content, encoding="utf-8")
            action = "Overwritten"
        else:
            atomic_write_text(path=path, text=content, encoding="utf-8")
            action = "Created"

        lines = content.count("\n")
        if content and not content.endswith("\n"):
            lines += 1

        logger.info(f"create_file: {action.lower()} {path_string} with {lines} lines")
        effect_kind = "create"

        if existed:
            effect_kind = "modify"

        return ToolResult(
            name="create_file",
            status="ok",
            output=f"✓ {action}: {path_string} ({lines} lines)",
            exit_code=0,
            command=call.command,
            result_kind="file_change",
            data={"path": path_string, "line_count": lines},
            effects=(
                ResourceEffect(
                    kind=effect_kind,
                    resource=path_string,
                    metadata={"resource_type": "filesystem"},
                ),
            ),
        )
    except Exception as error:
        logger.opt(exception=True).warning(f"create_file failed for {path_string}: {error}")
        return ToolResult(
            name="create_file",
            status="error",
            output=f"Write error: {error}",
            exit_code=1,
            command=call.command,
        )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="create_file",
        description="Create a new file or fully overwrite an existing one",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}),
            scheduling="serial",
            stream_phase="inline",
            allowed_roles=frozenset({"implement"}),
            streamed_write_capable=True,
        ),
        category="files",
        result_kind="file_change",
    ),
    handler=create_file,
    permission_assessor=assess_permission,
)
