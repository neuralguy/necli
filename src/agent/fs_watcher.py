"""Tracks metadata changes for workspace files already used by the agent

Classes:
    ExternalChange - Describes a created, modified, or deleted workspace file

Functions:
    capture_file_states - Captures modification times and sizes for selected workspace files
    diff_file_states - Reports external changes among tracked files while excluding agent writes
    format_changes_block - Renders changes for inclusion in a tool-results message
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass
class ExternalChange:
    """Describes a created, modified, or deleted workspace file"""

    op: Literal["created", "modified", "deleted"]
    path: str
    size: int = 0


def capture_file_states(
    working_dir: str,
    paths: set[str],
) -> dict[str, tuple[float, int] | None]:
    """Capture modification times and sizes for selected workspace files"""
    root = Path(working_dir).resolve()
    states: dict[str, tuple[float, int] | None] = {}

    for path in paths:
        file_path = Path(path)

        if not file_path.is_absolute():
            file_path = root / file_path

        try:
            normalized_path = str(file_path.resolve(strict=False).relative_to(root))
        except (OSError, RuntimeError, ValueError):
            continue

        try:
            stat_result = file_path.stat()
        except FileNotFoundError:
            states[normalized_path] = None
            continue
        except OSError:
            continue

        if file_path.is_file():
            states[normalized_path] = (stat_result.st_mtime, stat_result.st_size)

    return states


def diff_file_states(
    old: dict[str, tuple[float, int] | None],
    new: dict[str, tuple[float, int] | None],
    own_paths: set[str] | None = None,
) -> list[ExternalChange]:
    """Report external changes among tracked files while excluding agent writes"""
    own = set()

    if own_paths:
        own = {path.removeprefix("./").lstrip("/") for path in own_paths}

    changes: list[ExternalChange] = []

    for path, previous in old.items():
        if path in own:
            continue

        current = new.get(path)

        if previous is None and current is not None:
            changes.append(ExternalChange(op="created", path=path, size=current[1]))
        elif previous is not None and current is None:
            changes.append(ExternalChange(op="deleted", path=path, size=previous[1]))
        elif previous is not None and current is not None and previous != current:
            changes.append(ExternalChange(op="modified", path=path, size=current[1]))

    return changes


def format_changes_block(changes: list[ExternalChange]) -> str:
    """Render external changes for inclusion in a tool-results message"""
    if not changes:
        return ""

    icons = {"created": "✚", "modified": "✎", "deleted": "✗"}
    order = {"deleted": 0, "modified": 1, "created": 2}
    sorted_changes = sorted(
        changes,
        key=lambda change: (order[change.op], change.path),
    )
    lines = ["--- EXTERNAL FILE CHANGES (made outside the agent) ---"]
    omitted_count = 0

    for change in sorted_changes:
        if len(lines) - 1 >= 50:
            omitted_count += 1
            continue

        if change.op == "deleted":
            lines.append(f"{icons[change.op]} {change.op:<8} {change.path}")
        else:
            lines.append(
                f"{icons[change.op]} {change.op:<8} {change.path}  ({change.size}b)",
            )

    if omitted_count:
        lines.append(f"... and {omitted_count} more")

    lines.append("--- END EXTERNAL FILE CHANGES ---")
    return "\n".join(lines)
