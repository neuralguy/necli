from __future__ import annotations

from typing import Any, Mapping

from necli.core.models.subagents import SubagentTask
from necli.core.models.workspace import AgentPreset


def _task(*, raw: dict, location: str, phase: str, phase_index: int, brief: str,
          presets: Mapping[str, AgentPreset] | None) -> SubagentTask:
    """Resolve a schema-validated task and its runtime role contract"""
    role = raw.get("role", "implement").strip()

    preset = None
    preset_name = None

    if presets is not None:
        preset = presets.get(role)

        if preset is not None:
            preset_name = role
            role = preset.base

    if role == "merge":
        raise ValueError(f"{location}: {role} is reserved for automatic orchestration")

    if role not in {"scout", "implement", "verify"}:
        raise ValueError(f"{location}: unknown role {role!r}")

    acceptance = [item.strip() for item in raw.get("acceptance", [])]

    if role == "implement" and not acceptance:
        raise ValueError(f"{location}: implement requires acceptance criteria")

    model = raw.get("model", "default")
    provider = raw.get("provider", "default")

    if model is not None:
        model = model.strip()

        if model in ("main", "help"):
            raise ValueError(f"{location}: model {model!r} is reserved for internal routing")

    return SubagentTask(
        prompt=raw["prompt"].strip(), label=raw["label"].strip(),
        role=role, model=model, provider=provider, preset=preset_name, preset_snapshot=preset,
        depends_on=list(raw.get("depends_on", [])), acceptance=acceptance,
        phase=phase, phase_index=phase_index, brief=brief, effort=raw.get("effort", "default"),
        code=raw.get("code", False),
    )


def _run_summary(tasks: list[SubagentTask]) -> str:
    """Build the task label shown in started and finished run messages"""
    labels = [task.label or task.role for task in tasks]

    if len(labels) == 1:
        return f"1 task: {labels[0]}"

    if len(labels) > 10:
        labels = [*labels[:10], f"+{len(labels) - 10} more"]

    return f"{len(tasks)} tasks: {', '.join(labels)}"


def build_subagent_task_specs(args: dict[str, Any], *, mode: str = "swarm",
                              presets: Mapping[str, AgentPreset] | None = None) -> tuple[list[SubagentTask], str]:
    """Build validated requests and check runtime roles and dependency coverage"""
    if mode == "agent":
        tasks = [_task(raw=args, location="task 1", phase="", phase_index=0, brief="", presets=presets)]
        return tasks, _run_summary(tasks=tasks)

    if mode != "swarm":
        raise ValueError(f"subagent is unavailable in mode {mode!r}")

    tasks: list[SubagentTask] = []

    for phase_index, phase in enumerate(iterable=args["phases"], start=1):
        title = phase.get("name", f"Phase {phase_index}").strip()
        brief = phase.get("brief", "")

        if len(tasks) + len(phase["tasks"]) > 100:
            raise ValueError("swarm supports at most 100 tasks per invocation")

        for raw_task in phase["tasks"]:
            tasks.append(_task(raw=raw_task, location=f"task {len(tasks) + 1}", phase=title,
                               phase_index=phase_index, brief=brief, presets=presets))

    for index, task in enumerate(iterable=tasks, start=1):
        for dependency in task.depends_on:
            if dependency > len(tasks):
                raise ValueError(f"task {index}: depends_on references missing task {dependency}")

            if tasks[dependency - 1].phase_index >= task.phase_index:
                raise ValueError(
                    f"task {index} (phase {task.phase_index}): dependency {dependency} "
                    f"(phase {tasks[dependency - 1].phase_index}) must belong to an earlier phase. "
                    "Move the dependent task to a later phase. depends_on uses global 1-based task indices"
                )

    return tasks, _run_summary(tasks=tasks)
