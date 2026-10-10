from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, cast

from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.memory import MemoryRepository
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _write(*, call: ToolCall, repository: MemoryRepository, working_dir: str) -> ToolResult:
    """This function creates or updates a memory file"""
    args = call.args
    scope = args.get("scope", "project")

    path = repository.path(name=args["name"], working_dir=working_dir, scope=scope)
    existed = path.exists()

    try:
        mf = repository.write(
            name=args["name"],
            body=args["body"],
            mtype=args["type"],
            timestamp=datetime.now().astimezone().isoformat(timespec="seconds"),
            working_dir=working_dir,
            scope=scope,
        )
    except OSError as error:
        logger.opt(exception=True).warning(f"memory write failed: {error}")
        return ToolResult(
            name="memory",
            status="error",
            output=f"memory write failed: {type(error).__name__}: {error}",
            exit_code=1,
            command=call.command,
        )
    effect_kind = "create"

    if existed:
        effect_kind = "modify"

    return ToolResult(
        name="memory",
        status="ok",
        output=(
            f"=== path: {mf.path} ===\n"
            f"[scope={scope}, type={mf.type}, "
            f"created={mf.created}, updated={mf.updated}]\n{mf.body}"
        ),
        command=call.command,
        result_kind="text",
        data={"path": mf.path.name},
        effects=(
            ResourceEffect(
                kind=effect_kind, resource=mf.path.name, metadata={"resource_type": "memory"}
            ),
        ),
    )


def _list(*, call: ToolCall, repository: MemoryRepository, working_dir: str) -> ToolResult:
    """This function lists global and project memory files"""
    global_files = repository.scan(working_dir=working_dir, scope="global")
    project_files = repository.scan(working_dir=working_dir, scope="project")
    if not global_files and not project_files:
        return ToolResult(
            name="memory",
            status="ok",
            output="No memories saved yet (project or global)",
            command=call.command,
            effects=(
                ResourceEffect(
                    kind="read", resource="memory collection", metadata={"resource_type": "memory"}
                ),
            ),
        )

    lines: list[str] = []
    for scope_label, files in (("global", global_files), ("project", project_files)):
        for file in files:
            if file.body:
                body_part = file.body.splitlines()[0][:100]
            else:
                body_part = ""

            lines.append(
                f"- {file.path.name} [scope={scope_label}, type={file.type}, "
                f"created={file.created}, updated={file.updated}]: {body_part}"
            )
    return ToolResult(
        name="memory",
        status="ok",
        output="\n".join(lines),
        command=call.command,
        effects=(
            ResourceEffect(
                kind="read", resource="memory collection", metadata={"resource_type": "memory"}
            ),
        ),
    )


def _read(*, call: ToolCall, repository: MemoryRepository, working_dir: str) -> ToolResult:
    """This function reads one memory file from the requested scope"""
    args = call.args
    name = args["name"]
    scope = args.get("scope")

    if scope == "global":
        candidates = [(repository.path(name=name, scope="global"), "global")]
    elif scope == "project":
        candidates = [(repository.path(name=name, working_dir=working_dir), "project")]
    else:
        candidates = [
            (repository.path(name=name, working_dir=working_dir), "project"),
            (repository.path(name=name, scope="global"), "global"),
        ]

    for path, found_scope in candidates:
        memory_file = repository.read(path=path)
        if memory_file is not None:
            return ToolResult(
                name="memory",
                status="ok",
                output=(
                    f"=== path: {path} ===\n"
                    f"[scope={found_scope}, type={memory_file.type}, "
                    f"created={memory_file.created}, updated={memory_file.updated}]\n"
                    f"{memory_file.body}"
                ),
                command=call.command,
                result_kind="text",
                data={"path": path.name},
                effects=(
                    ResourceEffect(
                        kind="read", resource=path.name, metadata={"resource_type": "memory"}
                    ),
                ),
            )

    return ToolResult(
        name="memory",
        status="error",
        output=f"Memory '{name}' not found",
        exit_code=1,
        command=call.command,
    )


def _delete(*, call: ToolCall, repository: MemoryRepository, working_dir: str) -> ToolResult:
    """This function deletes one memory file from the requested scope"""
    args = call.args
    name = args["name"]
    scope = args.get("scope")

    if scope:
        scopes = (scope,)
    else:
        scopes = ("project", "global")

    for candidate_scope in scopes:
        try:
            memory_file = repository.delete(
                path=repository.path(
                    name=name,
                    working_dir=working_dir,
                    scope=candidate_scope,
                )
            )
        except OSError as error:
            logger.opt(exception=True).warning(f"memory delete failed: {error}")
            return ToolResult(
                name="memory",
                status="error",
                output=f"memory delete failed: {type(error).__name__}: {error}",
                exit_code=1,
                command=call.command,
            )

        if memory_file is not None:
            return ToolResult(
                name="memory",
                status="ok",
                output=(
                    f"=== path: {memory_file.path} ===\n"
                    f"[scope={candidate_scope}, type={memory_file.type}]\n"
                    f"Deleted memory '{memory_file.path.name}'"
                ),
                command=call.command,
                result_kind="text",
                data={"path": memory_file.path.name},
                effects=(
                    ResourceEffect(
                        kind="delete",
                        resource=memory_file.path.name,
                        metadata={"resource_type": "memory"},
                    ),
                ),
            )

    if name.endswith(".md"):
        filename = name
    else:
        filename = f"{name}.md"

    return ToolResult(
        name="memory",
        status="error",
        output=f"Memory '{filename}' not found",
        exit_code=1,
        command=call.command,
    )


class MemoryTool:
    """Execute memory actions through an injected repository"""

    def __init__(self, *, repository: MemoryRepository) -> None:
        """Store the persistent memory repository"""
        self.repository = repository

    def execute(self, *, call: ToolCall, working_directory: Path) -> ToolResult:
        """Dispatch a validated memory action in the actual run directory"""
        return {
            "write": _write,
            "list": _list,
            "read": _read,
            "delete": _delete,
        }[call.args["action"]](
            call=call, repository=self.repository, working_dir=str(working_directory)
        )


def execute_unbound_memory(*, call: ToolCall) -> ToolResult:
    """Reject execution without an injected repository"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires an injected memory repository")


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the requested memory action for permission review"""
    action = call.args["action"]
    level = "read_only"
    if action in {"write", "delete"}:
        level = "tool"

    return PermissionRequest(
        risk=RiskAssessment(level=level, facts=(f"Memory action: {action}",)),
        operation="memory",
        resources=(call.args.get("name", "memory collection"),),
        parameters={"action": action, "scope": call.args.get("scope", "project")},
    )


def _memory_schema(*, mode: str) -> dict[str, Any]:
    """Return the memory input schema restricted to its permitted mode actions"""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["write", "list", "read", "delete"]},
            "name": {"type": "string", "minLength": 1, "description": "Short memory file name"},
            "body": {"type": "string", "minLength": 1, "description": "The fact content"},
            "type": {
                "type": "string",
                "enum": ["user", "feedback", "project", "reference"],
                "description": "Memory type",
            },
            "scope": {
                "type": "string",
                "enum": ["project", "global"],
                "description": "project (default) — memory of the current project. global — cross-project fact (about the user/general preferences), visible in all projects",
            },
        },
        "required": ["action"],
        "allOf": [
            {
                "if": {"properties": {"action": {"const": "write"}}},
                "then": {"required": ["name", "body", "type"]},
            },
            {
                "if": {"properties": {"action": {"enum": ["read", "delete"]}}},
                "then": {"required": ["name"]},
            },
        ],
    }

    if mode in {"planning", "swarm"}:
        cast(dict[str, Any], schema["properties"]["action"])["enum"] = ["list", "read"]
        schema["allOf"] = [
            {"if": {"properties": {"action": {"const": "read"}}}, "then": {"required": ["name"]}}
        ]

    return schema


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="memory",
        description="Manage persistent memory. For write, name, body, and type are required. For read and delete, name is required",
        input_schema=_memory_schema(mode="agent"),
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode),
            scheduling="serial",
            stream_phase="inline",
            allowed_roles=frozenset({"scout", "verifier"}),
        ),
        category="memory",
    ),
    handler=execute_unbound_memory,
    permission_assessor=assess_permission,
    mode_schema=_memory_schema,
)
