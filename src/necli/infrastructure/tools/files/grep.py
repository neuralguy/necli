from __future__ import annotations

import fnmatch
import os
import re
import warnings
from collections.abc import Iterator
from pathlib import Path
from threading import Lock

from necli.application.workspace_context import SandboxDenied, checked_path, resolve_path
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.infrastructure.filesystem.policy import is_ignored_dir
from necli.core.models.tools import ToolCall, ToolResult


_regex_compile_lock = Lock()


def _visible_files(root: Path) -> Iterator[tuple[Path, Path]]:
    """Yield visible files and their paths relative to the search root"""
    if root.is_file():
        yield root, Path(root.name)
        return

    for directory, directories, files in os.walk(top=root, followlinks=False):
        try:
            checked_path(path=Path(directory))
        except SandboxDenied:
            directories.clear()
            continue

        directories[:] = [
            name for name in directories
            if not name.startswith(".") and not is_ignored_dir(name=name)
        ]

        for name in files:
            if name.startswith(".") or is_ignored_dir(name=name):
                continue

            path = Path(directory) / name

            try:
                target = checked_path(path=path)
            except SandboxDenied:
                continue

            if target.is_file():
                yield target, path.relative_to(root)


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess a read-only file search operation"""
    path = call.args["path"]
    return PermissionRequest(risk=RiskAssessment(level="read_only", facts=("Searches filesystem content",)), operation="grep", resources=(path,), parameters={"path": path})


def execute_grep(call: ToolCall) -> ToolResult:
    """Search file contents or list files matching include globs"""
    args = call.args
    path_arg = args["path"]
    root = resolve_path(path=path_arg)
    command = f"grep {path_arg}"
    if not root.is_dir() and not root.is_file():
        return ToolResult(
            name="grep",
            status="error",
            exit_code=1,
            command=command,
            output=f"Search path is not a file or directory: {path_arg}",
        )

    pattern = args.get("pattern")
    include_value: str | list[str] | None = args.get("include")
    include: list[str] = []
    if isinstance(include_value, str):
        include.append(include_value)
    elif include_value is not None:
        include.extend(include_value)

    regex = None
    if pattern is not None:
        flags = 0

        if not args["case_sensitive"]:
            flags = re.IGNORECASE

        try:
            with _regex_compile_lock, warnings.catch_warnings():
                warnings.filterwarnings(action="error", category=FutureWarning, module=re.escape(pattern=__name__))
                regex = re.compile(pattern=pattern, flags=flags)
        except (re.error, FutureWarning) as exc:
            return ToolResult(
                name="grep",
                status="error",
                exit_code=1,
                command=command,
                output=f"Invalid regular expression: {exc}",
            )

    limit = args["max_results"]
    file_matches: list[tuple[str, list[str]]] = []
    listing: list[str] = []
    for file_path, relative in _visible_files(root=root):
        relative_text = relative.as_posix()
        if include and not any(
            fnmatch.fnmatchcase(
                name=relative_text.casefold(), pat=mask.replace("\\", "/").casefold()
            )
            for mask in include
        ):
            continue

        if regex is None:
            listing.append(relative_text)

            if len(listing) >= limit:
                break

            continue

        lines: list[str] = []

        try:
            with file_path.open(encoding="utf-8", errors="replace") as source:
                number = 0

                for raw_line in source:
                    for line in raw_line.splitlines():
                        number += 1

                        if regex.search(string=line):
                            lines.append(f"  Line {number}: {line}")

                            if sum(len(group) for _relative, group in file_matches) + len(lines) >= limit:
                                break

                    if sum(len(group) for _relative, group in file_matches) + len(lines) >= limit:
                        break

        except OSError:
            continue

        if lines:
            file_matches.append((relative_text, lines))

        if sum(len(group) for _relative, group in file_matches) >= limit:
            break

    effects = (ResourceEffect(kind="read", resource=path_arg, metadata={"resource_type": "filesystem"}),)

    if regex is None:
        if not listing:
            return ToolResult(
                name="grep",
                status="ok",
                exit_code=0,
                command=command,
                output="No matches found",
                result_kind="search_results",
                data={"matches": 0, "files": []},
                effects=effects,
            )

        summary = f"{len(listing)} file(s)"

        if len(listing) >= limit:
            summary += " (limited)"

        return ToolResult(
            name="grep",
            status="ok",
            exit_code=0,
            command=command,
            output=f"{summary}:\n" + "\n".join(listing),
            result_kind="search_results",
            data={"matches": len(listing), "files": listing},
            effects=effects,
        )

    match_count = sum(len(group) for _relative, group in file_matches)

    if not file_matches:
        return ToolResult(
            name="grep",
            status="ok",
            exit_code=0,
            command=command,
            output="No matches found",
            result_kind="search_results",
            data={"matches": 0, "files": []},
            effects=effects,
        )

    summary = f"{match_count} matches"

    if match_count >= limit:
        summary += " (limited)"

    blocks: list[str] = []

    for relative_text, group in file_matches:
        if blocks:
            blocks.append("")

        blocks.append(f"{relative_text}:")
        blocks.extend(group)

    return ToolResult(
        name="grep",
        status="ok",
        exit_code=0,
        command=command,
        output=f"{summary}:\n" + "\n".join(blocks),
        result_kind="search_results",
        data={"matches": match_count, "files": blocks},
        effects=effects,
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="grep",
        description="Search file contents with a regular expression or list files by include globs. Path may be a file or directory. Directories are searched recursively while automatically excluding hidden directories, dependencies, caches, build output, and other project junk",
        input_schema={"type": "object", "properties": {"pattern": {"type": "string", "minLength": 1, "pattern": r"\S", "description": "Python regular expression to find in file contents"}, "path": {"type": "string", "minLength": 1, "pattern": r"\S", "description": "File or directory to search", "default": "."}, "include": {"oneOf": [{"type": "string", "minLength": 1, "pattern": r"\S"}, {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1, "pattern": r"\S"}}], "description": "File glob(s), such as '*.py' or 'src/**/*.ts'. This can also specify a file path"}, "case_sensitive": {"type": "boolean", "description": "Match case exactly, default false", "default": False}, "max_results": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Maximum results, default 100", "default": 100}}, "anyOf": [{"required": ["pattern"]}, {"required": ["include"]}], "additionalProperties": False},
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="parallel_safe", stream_phase="inline", read_only=True, allowed_roles=frozenset({"implement", "scout", "verify", "merge"})),
        category="files",
        result_kind="search_results",
    ),
    handler=execute_grep,
    permission_assessor=assess_permission,
)
