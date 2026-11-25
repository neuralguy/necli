"""Git-backed changed-line extraction for isolated worker workspaces."""
from __future__ import annotations

import re
import shlex
import subprocess

from necli.core.models.workspace import WorkspaceLease

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def git_changed_ranges(*, lease: WorkspaceLease) -> dict[str, tuple[str, ...]]:
    """Read a task-local diff relative to the task's own base, without staging files."""
    if not lease.base_sha:
        return {}
    try:
        completed = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff", "--no-ext-diff", "--no-color", "-U0", lease.base_sha, "--"],
            cwd=lease.path, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if completed.returncode:
        return {}
    changes: dict[str, list[str]] = {}
    current: str | None = None
    for line in completed.stdout.splitlines():
        if line.startswith("diff --git "):
            try:
                fields = shlex.split(line)
            except ValueError:
                current = None
                continue
            current = fields[3][2:] if len(fields) >= 4 and fields[3].startswith("b/") else None
            if current is not None:
                changes.setdefault(current, [])
        elif line == "+++ /dev/null" and current is not None:
            changes[current] = ["deleted"]
        elif line.startswith("+++ b/") and current is not None:
            current = line[6:]
            changes.setdefault(current, [])
        elif current is not None:
            match = _HUNK.match(line)
            if match:
                start = int(match.group(1))
                count = int(match.group(2) or 1)
                if count:
                    changes[current].append(f"{start}-{start + count - 1}")
                else:
                    changes[current].append(f"{max(1, start)} (deletion)")
    return {path: tuple(spans) for path, spans in changes.items() if spans}
