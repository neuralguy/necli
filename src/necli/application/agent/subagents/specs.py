from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from necli.core.models.subagents import SubagentTask
from necli.core.models.workspace import AgentPreset


def build_subagent_task(*, raw: dict, location: str, phase: str, phase_index: int, brief: str,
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

    if raw.get("code") and role != "scout":
        raise ValueError(f"{location}: code is only available for scout")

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


def build_subagent_task_specs(args: dict[str, Any], *, mode: str = "agent",
                              presets: Mapping[str, AgentPreset] | None = None) -> tuple[list[SubagentTask], str]:
    """Build the standalone delegation request"""
    if mode != "agent":
        raise ValueError(f"subagent is unavailable in mode {mode!r}")

    task = build_subagent_task(raw=args, location="task 1", phase="", phase_index=0, brief="", presets=presets)
    return [task], f"1 task: {task.label}"
