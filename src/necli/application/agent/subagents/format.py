from __future__ import annotations

from os import path

from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.application.agent.subagents.changes import changed_block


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
        f"elapsed_seconds: {result.elapsed}\n"
        f"status: {result.status if result.status != 'ok' else ('error' if result.error else 'ok')}"
    )


def _git_lines(result: SubagentResult) -> list[str]:
    """Build the git summary lines for one completed subagent result"""
    lines = [f"branch: {result.branch}"]

    if not result.has_changes:
        lines.append("no changes (nothing to merge)")
        return lines

    if result.error and not result.commits_count:
        lines.append("uncommitted changes kept for inspection")

        if result.worktree_path:
            lines.append(f"worktree: {result.worktree_path}")
    elif result.error and result.commits_count:
        lines.append("partial implementation committed for verification")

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

    if result.commit_sha:
        lines.append(f"commit: {result.commit_sha[:12]}")
    return lines


def format_subagent_block(result: SubagentResult, total: int) -> str:
    """Format one completed subagent result as a markdown block"""
    lines = [_heading(result=result, total=total)]

    if result.error:
        lines.append(f"error: {result.error}")

    lines.append(result.response.strip())
    if result.changed_ranges:
        lines.append(changed_block(result.changed_ranges))

    if result.branch:
        lines.append("")
        lines.append("--- Git ---")
        lines.extend(_git_lines(result=result))

    return "\n".join(lines)


def format_subagent_results(
    results: list[SubagentResult],
    run_dir: str | None = None,
    tasks: list[SubagentTask] | None = None,
) -> str:
    """Show statuses for all tasks, and detailed outputs only for terminal tasks.

    The runtime owns the full responses and saves them to results/<index>.md.
    A worker's final answer is not repeated to main when verify consumes it.
    """
    parts: list[str] = []
    if run_dir:
        parts.append(f"Progress log: {path.join(run_dir, 'progress.md')}")

    if tasks is not None:
        parts.append("Task statuses (1-based indexes):")
        for result in results:
            index = result.task_index
            role = tasks[index].preset or tasks[index].role
            status = result.status if result.status != "ok" or not result.error else "error"
            model = result.model_label or "n/a"
            line = f"{index + 1}: {role} | {model} | {status}"
            if result.error:
                line += f" | {result.error}"
            if run_dir:
                line += f" | {path.join(run_dir, 'results', str(index + 1) + '.md')}"
            parts.append(line)

        predecessors = {dependency - 1 for task in tasks for dependency in task.depends_on}
        terminal = {index for index in range(len(tasks)) if index not in predecessors}
        for result in results:
            if result.task_index in terminal or (tasks[result.task_index].role == "verify" and result.status != "ok"):
                parts.append(format_subagent_block(result=result, total=len(results)))
    else:
        for result in results:
            parts.append(format_subagent_block(result=result, total=len(results)))
    return "\n\n".join(parts)
