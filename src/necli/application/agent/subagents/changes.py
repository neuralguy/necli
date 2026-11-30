"""Task-local changed-line reports owned by the subagent runtime, not the model."""
from __future__ import annotations

import difflib
from pathlib import Path

from necli.application.workspace_context import SandboxDenied, checked_path
from necli.core.models.tools import ToolCall


def _read_lines(path: Path) -> tuple[str, ...] | None:
    """Read a tracked file only if it remains inside the tool policy"""
    try:
        target = checked_path(path=path)
    except SandboxDenied:
        return None

    if not target.is_file():
        return None

    return tuple(target.read_bytes().decode("utf-8", errors="replace").splitlines())


def _ranges(before: tuple[str, ...] | None, after: tuple[str, ...] | None) -> tuple[str, ...]:
    if before == after:
        return ()
    if after is None:
        return ("deleted",)
    if before is None:
        return (f"1-{len(after)}",) if after else ("empty file",)
    lines: list[str] = []
    for operation, _i1, _i2, j1, j2 in difflib.SequenceMatcher(
        a=before, b=after, autojunk=False,
    ).get_opcodes():
        if operation == "equal":
            continue
        if j1 == j2:
            lines.append(f"{max(1, j1)} (deletion)")
        else:
            lines.append(f"{j1 + 1}-{j2}")
    return tuple(lines)


class TaskChanges:
    """Capture the pre-write state once per path, without snapshotting the project."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._before: dict[str, tuple[str, ...] | None] = {}

    def before_tool(self, call: ToolCall, *, writable: bool = True) -> None:
        if not writable:
            return
        raw = call.args.get("path")
        if not isinstance(raw, str) or not raw:
            return
        path = Path(raw)
        if not path.is_absolute():
            path = self.root / path
        path = path.resolve()
        if not path.is_relative_to(self.root):
            return
        relative = path.relative_to(self.root).as_posix()
        if relative not in self._before:
            self._before[relative] = _read_lines(path)

    def report(self) -> dict[str, tuple[str, ...]]:
        result: dict[str, tuple[str, ...]] = {}
        for relative, before in self._before.items():
            if relative in result:
                continue
            spans = _ranges(before, _read_lines(self.root / relative))
            if spans:
                result[relative] = spans
        return dict(sorted(result.items()))


def changed_block(ranges: dict[str, tuple[str, ...]]) -> str:
    """Generate authoritative changed ranges for successor prompts."""
    lines = ["CHANGED (runtime)"]
    lines.extend(f"{path} - {', '.join(spans)}" for path, spans in sorted(ranges.items()))
    if len(lines) == 1:
        lines.append("none")
    return "\n".join(lines)
