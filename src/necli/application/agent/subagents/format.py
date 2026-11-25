from __future__ import annotations

from pathlib import Path

from necli.application.agent.subagents.changes import changed_block
from necli.application.agent.subagents.contracts import parse_scout_reference
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall
from necli.core.ports.tools import ToolExecutor


async def expand_scout_ranges(*, text: str, executor: ToolExecutor, working_directory: Path) -> str:
    """Replace standalone scout file references with source read from the worker workspace"""
    parts: list[str] = []
    section = ""

    for line in text.splitlines():
        heading = line.strip().lstrip("#").strip().strip("*:")

        if heading in {"FINDINGS", "CODE", "IMPORTS"}:
            section = heading
            parts.append(line)
            continue

        if section != "CODE":
            parts.append(line)
            continue

        reference = parse_scout_reference(line=line)

        if reference is None:
            parts.append(line)
            continue

        filename, start, end = reference
        header = f"{filename} - {start}:{end}"

        result = await executor.execute(
            call=ToolCall(
                command=f"read {filename}", tool_name="read",
                args={"path": filename, "offset": start - 1, "limit": end - start + 1},
            ),
            working_directory=working_directory,
        )

        if result.status == "error":
            parts.append(f"{header}\n[source unavailable: {result.output}]")
            continue

        body = result.output.partition("\n")[2]
        source_lines: list[str] = []

        for number, source_line in enumerate(body.splitlines(), start=start):
            source_lines.append(source_line.removeprefix(f"{number}: "))

        body = "\n".join(source_lines)
        fence = "```"

        while fence in body:
            fence += "`"

        parts.append(f"{header}\n{fence}\n{body}\n{fence}")

    return "\n".join(parts)


def _format_duration(seconds: float) -> str:
    """Render elapsed seconds as a compact wall-clock duration"""
    minutes, secs = divmod(int(seconds), 60)

    if minutes:
        return f"{minutes}m {secs}s"

    return f"{secs}s"


def _format_tokens(tokens: int) -> str:
    """Render token counts compactly with thousands rounding"""
    if tokens >= 1000:
        thousands = round(tokens / 1000)
        return f"{thousands}k"

    return str(tokens)


def _status_word(result: SubagentResult) -> str:
    """Map a result status to a compact outcome word"""
    if result.status == "skipped":
        return "skipped"

    if result.status != "ok" or result.error:
        return "failed"

    return "done"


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


def format_subagent_block(result: SubagentResult, name: str | None = None) -> str:
    """Format one completed subagent result as a compact status block"""
    worker = result.label or name or "worker"
    heading = (
        f"{result.task_index + 1}. {worker} — {_status_word(result=result)} "
        f"(model {result.model_label or 'n/a'}, {_format_duration(seconds=result.elapsed)}, "
        f"{_format_tokens(tokens=result.tokens)} tokens)"
    )
    lines = [heading]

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
    tasks: list[SubagentTask] | None = None,
) -> str:
    """Show compact per-task statuses with detailed outputs of terminal tasks"""
    if tasks is None:
        return "\n\n".join(format_subagent_block(result=result) for result in results)

    predecessors = {dependency - 1 for task in tasks for dependency in task.depends_on}
    terminal = {index for index in range(len(tasks)) if index not in predecessors}
    blocks = []

    for result in results:
        index = result.task_index

        if index in terminal or tasks[index].role == "scout" or (tasks[index].role == "verify" and result.status != "ok"):
            blocks.append(format_subagent_block(result=result, name=tasks[index].role))

    return "\n\n".join(blocks)
