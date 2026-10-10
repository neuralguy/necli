from __future__ import annotations

from os import path

from necli.core.models.subagents import SubagentResult


def _heading(result: SubagentResult, total: int) -> str:
    """Build the markdown heading for one completed subagent result"""
    meta = ""

    if result.phase:
        meta = f" [{result.phase}]"

    label = ""

    if result.label:
        label = f" {result.label}"

    return (
        f"## Subagent {result.task_index + 1}/{total}{meta}{label}\n"
        f"iterations: {result.iterations}\n"
        f"elapsed_seconds: {result.elapsed}"
    )


def _git_lines(result: SubagentResult) -> list[str]:
    """Build the git summary lines for one completed subagent result"""
    lines = [f"branch: {result.branch}"]

    if not result.has_changes:
        lines.append("no changes (nothing to merge)")
        return lines

    if result.error:
        lines.append("uncommitted changes kept for inspection")

        if result.worktree_path:
            lines.append(f"worktree: {result.worktree_path}")

    if result.files_changed:
        lines.append(f"files ({len(result.files_changed)}):")

        for file_path in result.files_changed[:30]:
            lines.append(f"  {file_path}")

        if len(result.files_changed) > 30:
            lines.append(f"  ... +{len(result.files_changed) - 30} more")

    if result.diff_stat:
        lines.append("")
        lines.append(result.diff_stat)

    if result.error:
        return lines

    lines.append("")

    if result.commit_sha:
        base_short = result.commit_sha[:12]
    else:
        base_short = result.branch or ""

    lines.append(
        f"To merge: git merge --no-ff {result.branch}    (or: git cherry-pick {base_short})"
    )

    if result.commit_sha:
        lines.append(f"To inspect: git show {base_short}    git log -p {result.branch} -1")
    else:
        lines.append(f"To inspect: git log {result.branch}")

    lines.append(f"To discard: git branch -D {result.branch}")
    return lines


def format_subagent_block(result: SubagentResult, total: int) -> str:
    """Format one completed subagent result as a markdown block"""
    lines = [_heading(result=result, total=total)]

    if result.error:
        lines.append(f"error: {result.error}")

    lines.append(result.response.strip())

    if result.branch:
        lines.append("")
        lines.append("--- Git ---")
        lines.extend(_git_lines(result=result))

    return "\n".join(lines)


def format_subagent_results(
    results: list[SubagentResult],
    run_dir: str | None = None,
) -> str:
    """Format completed subagent results for the main agent"""
    parts: list[str] = []

    if run_dir:
        parts.append(
            "(incremental progress log of this run: "
            f"{path.join(run_dir, 'progress.md')} — each subagent was "
            "appended the moment it finished)"
        )

    for result in results:
        parts.append(format_subagent_block(result=result, total=len(results)))

    return "\n\n".join(parts)
