"""Search visible project files by regular expression or include glob

Functions:
    _visible_files - Yields searchable files and their paths relative to the search root
    execute_grep - Searches file contents or lists files matching include globs
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterator
from pathlib import Path

from agent.workspace import resolve_path
from config.constants import is_ignored_dir
from tools.runtime.models import ToolCall, ToolResult


def _visible_files(root: Path) -> Iterator[tuple[Path, Path]]:
    """Yield visible files and their paths relative to the search root"""
    if root.is_file():
        yield root, Path(root.name)
        return

    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if any(part.startswith(".") or is_ignored_dir(name=part) for part in relative.parts):
            continue

        if path.is_file():
            yield path, relative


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
        # Matches user-supplied regular expressions against content lines
        try:
            flags = 0
            if not args["case_sensitive"]:
                flags = re.IGNORECASE
            regex = re.compile(pattern=pattern, flags=flags)
        except re.error as exc:
            return ToolResult(
                name="grep",
                status="error",
                exit_code=1,
                command=command,
                output=f"Invalid regular expression: {exc}",
            )

    limit = args["max_results"]
    results: list[str] = []
    matched_files = 0
    for file_path, relative in _visible_files(root=root):
        relative_text = relative.as_posix()
        if include and not any(fnmatch.fnmatch(name=relative_text, pat=mask) for mask in include):
            continue

        if regex is None:
            results.append(relative_text)
            if len(results) >= limit:
                break
            continue

        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        file_matched = False
        for number, line in enumerate(text.splitlines(), start=1):
            if regex.search(string=line):
                results.append(f"{relative_text}:{number}:{line}")
                file_matched = True
                if len(results) >= limit:
                    break

        if file_matched:
            matched_files += 1

        if len(results) >= limit:
            break

    if not results:
        return ToolResult(
            name="grep",
            status="ok",
            exit_code=0,
            command=command,
            output="No matches found",
        )
    summary = f"{len(results)} result(s)"
    if regex is not None:
        summary += f" in {matched_files} file(s)"

    if len(results) >= limit:
        summary += f" (limited to {limit})"

    return ToolResult(
        name="grep",
        status="ok",
        exit_code=0,
        command=command,
        output=f"{summary}:\n" + "\n".join(results),
    )
