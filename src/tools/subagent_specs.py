"""Convert validated subagent orchestration arguments into executable task specifications

Functions:
    _normalize_task - Converts one validated task object into the format consumed by subagent runners
    _fill_default_phase - Adds the run name to tasks that do not declare a display phase
    build_subagent_task_specs - Builds single, parallel, or phased task specifications
"""

from __future__ import annotations

from typing import Any


def _normalize_task(
    raw: dict[str, Any],
    *,
    phase: str = "",
    dependencies: list[int] | None = None,
) -> dict[str, Any]:
    """Normalize one validated task and merge inherited dependencies into it"""
    task: dict[str, Any] = {
        "prompt": raw["prompt"].strip(),
        "role": raw["role"].strip(),
    }
    for key in ("model", "preset", "label", "model_route"):
        if key in raw:
            task[key] = raw[key].strip()

    if "phase" in raw:
        task_phase = raw["phase"].strip()
    else:
        task_phase = phase

    if task_phase:
        task["phase"] = task_phase

    task_dependencies = list(raw.get("depends_on", []))
    if dependencies:
        task_dependencies.extend(dependencies)

    if task_dependencies:
        task["depends_on"] = sorted(set(task_dependencies))

    return task


def _fill_default_phase(tasks: list[dict[str, Any]], default_phase: str) -> None:
    """Set the run name as the display phase for tasks without an explicit phase"""
    for task in tasks:
        if "phase" not in task:
            task["phase"] = default_phase


def build_subagent_task_specs(args: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Build task specifications and a summary for one validated orchestration shape"""
    name = (args.get("name") or args.get("goal") or "subagents").strip()

    if "prompt" in args:
        tasks = [_normalize_task(raw=args)]
        orchestration = "single"
    elif "phases" in args:
        tasks = []
        previous_phase: list[int] = []
        for phase_index, phase_raw in enumerate(args["phases"], start=1):
            phase_name = (
                phase_raw.get("name") or phase_raw.get("title") or f"Phase {phase_index}"
            ).strip()
            if "depends_on" in phase_raw:
                phase_dependencies = phase_raw["depends_on"]
            else:
                phase_dependencies = previous_phase

            phase_start = len(tasks)
            for raw_task in phase_raw["tasks"]:
                tasks.append(
                    _normalize_task(
                        raw=raw_task,
                        phase=phase_name,
                        dependencies=phase_dependencies,
                    )
                )
                if len(tasks) == 100:
                    break

            previous_phase = list(range(phase_start + 1, len(tasks) + 1))
            if len(tasks) == 100:
                break

        orchestration = "phases"
    else:
        tasks = [_normalize_task(raw=raw_task) for raw_task in args["tasks"]]
        tasks = tasks[:100]
        orchestration = "parallel"

    _fill_default_phase(tasks=tasks, default_phase=name)
    return tasks, f"{name} · {orchestration} · {len(tasks)} task(s)"
