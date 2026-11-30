from dataclasses import dataclass
from typing import Literal

from necli.application.prompts.runtime_events import format_runtime_event


@dataclass
class ExternalChange:
    """Describe a created, modified, or deleted workspace file"""

    op: Literal["created", "modified", "deleted"]
    path: str
    size: int = 0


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
    sorted_changes = sorted(changes, key=lambda change: (order[change.op], change.path))
    lines = []
    omitted_count = 0

    for change in sorted_changes:
        if len(lines) - 1 >= 50:
            omitted_count += 1
            continue

        if change.op == "deleted":
            lines.append(f"{icons[change.op]} {change.op:<8} {change.path}")
        else:
            lines.append(f"{icons[change.op]} {change.op:<8} {change.path}  ({change.size}b)")

    if omitted_count:
        lines.append(f"... and {omitted_count} more")

    return format_runtime_event("external_file_changes", "\n".join(lines))
