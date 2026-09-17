"""This module executes persistent-memory actions for the agent

Functions:
    _write - This function creates or updates one memory file
    _list - This function lists global and project memory files
    _read - This function reads one memory file from the requested scope
    _delete - This function deletes one memory file from the requested scope
    memory - This function dispatches the validated memory action
"""

from __future__ import annotations

from datetime import datetime

from agent.workspace import get_working_dir
from config.logger import logger
from config.settings import memory_enabled
from memory.memdir import (
    delete_memory,
    memory_path,
    read_memory,
    scan_memories,
    write_memory,
)
from tools.runtime.models import ToolCall, ToolResult


def _write(call: ToolCall) -> ToolResult:
    """This function creates or updates a memory file"""
    args = call.args

    try:
        mf = write_memory(
            name=args["name"],
            body=args["body"],
            mtype=args["type"],
            timestamp=datetime.now().astimezone().isoformat(timespec="seconds"),
            working_dir=get_working_dir(),
            scope=args.get("scope", "project"),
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
    return ToolResult(
        name="memory",
        status="ok",
        output=(
            f"=== path: {mf.path} ===\n"
            f"[scope={args.get('scope', 'project')}, type={mf.type}, "
            f"created={mf.created}, updated={mf.updated}]\n{mf.body}"
        ),
        command=call.command,
    )


def _list(call: ToolCall) -> ToolResult:
    """This function lists global and project memory files"""
    global_files = scan_memories(working_dir=get_working_dir(), scope="global")
    project_files = scan_memories(working_dir=get_working_dir(), scope="project")
    if not global_files and not project_files:
        return ToolResult(
            name="memory",
            status="ok",
            output="No memories saved yet (project or global)",
            command=call.command,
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
    )


def _read(call: ToolCall) -> ToolResult:
    """This function reads one memory file from the requested scope"""
    args = call.args
    name = args["name"]
    scope = args.get("scope")

    working_dir = get_working_dir()
    if scope == "global":
        candidates = [(memory_path(name=name, scope="global"), "global")]
    elif scope == "project":
        candidates = [(memory_path(name=name, working_dir=working_dir), "project")]
    else:
        candidates = [
            (memory_path(name=name, working_dir=working_dir), "project"),
            (memory_path(name=name, scope="global"), "global"),
        ]

    for path, found_scope in candidates:
        memory_file = read_memory(path=path)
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
            )

    return ToolResult(
        name="memory",
        status="error",
        output=f"Memory '{name}' not found",
        exit_code=1,
        command=call.command,
    )


def _delete(call: ToolCall) -> ToolResult:
    """This function deletes one memory file from the requested scope"""
    args = call.args
    name = args["name"]
    scope = args.get("scope")
    working_dir = get_working_dir()

    if scope:
        scopes = (scope,)
    else:
        scopes = ("project", "global")

    for candidate_scope in scopes:
        try:
            memory_file = delete_memory(
                name=name,
                working_dir=working_dir,
                scope=candidate_scope,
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


def memory(call: ToolCall) -> ToolResult:
    """This function dispatches the validated memory action"""
    if not memory_enabled():
        return ToolResult(
            name="memory",
            status="error",
            output="Memory is disabled in /settings",
            exit_code=1,
            command=call.command,
        )

    return {
        "write": _write,
        "list": _list,
        "read": _read,
        "delete": _delete,
    }[call.args["action"]](call)
