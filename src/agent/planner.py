"""Manage task plans, command application, presentation, and persistence

Classes:
    StepStatus: Defines the supported lifecycle states for one plan step
    PlanStep: Stores one titled plan step and its lifecycle state
        to_dict: Serializes the step for replay storage
        from_dict: Deserializes a validated step mapping
    Plan: Stores a goal and its ordered execution steps
        set_steps: Replaces all steps from validated mappings
        ensure_progress: Preserves one active step and starts the next pending step
        update_step: Changes one step and advances progress after completion
        add_step: Inserts one step while preserving a single active step
        remove_step: Removes one step and advances progress when required
        total: Returns the number of steps
        done_count: Returns the number of finished or skipped steps
        current_step: Returns the active step or first pending step
        current_step_index: Returns the active index or first pending index
        is_complete: Reports whether every step is finished or skipped
        progress_str: Formats completed and total step counts
        render_for_context: Renders the relevant step window for model context
    PlanCommand: Stores one schema-validated planning action and its input data
    PlanCommandResult: Stores the observable outcome of applying one planning action

Functions:
    _parse_status: Converts an exact schema status into its enum member
    plan_command_from_args: Constructs a planning command from validated tool arguments
    strip_plan_progress: Removes echoed plan progress lines from response text
    _step_index: Converts a one-based command index into an existing step index
    _insertion_index: Converts a one-based command index into an insertion index
    _resolve_step_index: Resolves an update target by index, title, or current step
    _update_items: Expands single and batch update data into a common sequence
    _resolved_updates: Resolves update targets and statuses through one pipeline
    _resolve_remove_index: Resolves a remove command target
    apply_plan_command: Applies one command and returns its observable outcome
    plan_to_snapshot: Serializes a plan for replay storage
    _truncate_goal: Normalizes and truncates a goal for compact presentation
    render_plan_panel: Renders a plan as a Rich group
    _render_plan_markdown: Serializes a plan into its persisted Markdown format
    _parse_plan_markdown: Parses a persisted plan from Markdown
    _plan_path: Returns the persisted plan path for a directory
    save_plan_file: Persists a plan atomically
    load_plan_file: Loads a persisted plan when present
    delete_plan_file: Deletes a persisted plan when present
"""

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from rich.console import Group
from rich.text import Text

from config.atomic import atomic_write_text
from config.themes import t


class StepStatus(str, Enum):
    """Define the supported lifecycle states for one plan step"""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    SKIPPED = "skipped"


def _parse_status(value: object) -> StepStatus | None:
    """Convert an exact schema status into its enum member"""
    if not isinstance(value, str):
        return None

    try:
        return StepStatus(value=value)
    except ValueError:
        return None


@dataclass(slots=True)
class PlanStep:
    """Store one titled plan step and its lifecycle state"""

    title: str
    status: StepStatus = StepStatus.PENDING

    def to_dict(self) -> dict[str, str]:
        """Serialize the step for replay storage"""
        return {"title": self.title, "status": self.status.value}

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "PlanStep":
        """Deserialize a validated step mapping"""
        title = data.get("title")

        if not isinstance(title, str) or not title.strip():
            raise ValueError("Plan step title must contain text")

        status = _parse_status(value=data.get("status", StepStatus.PENDING.value))

        if status is None:
            raise ValueError("Plan step status is invalid")

        return cls(title=title.strip(), status=status)


@dataclass(slots=True)
class Plan:
    """Store a goal and its ordered execution steps"""

    goal: str
    steps: list[PlanStep] = field(default_factory=list)

    def set_steps(self, steps: list[object]) -> None:
        """Replace all steps from validated mappings"""
        parsed_steps: list[PlanStep] = []

        for step in steps:
            if not isinstance(step, dict):
                raise TypeError("Plan steps must be objects")

            parsed_steps.append(PlanStep.from_dict(data=step))

        self.steps = parsed_steps

    def ensure_progress(self, preferred_start: int = 0) -> int | None:
        """Preserve one active step and start the next pending step"""
        active_indices = [
            index for index, step in enumerate(self.steps) if step.status == StepStatus.IN_PROGRESS
        ]

        if active_indices:
            active_index = active_indices[0]

            for index in active_indices[1:]:
                self.steps[index].status = StepStatus.PENDING

            return active_index

        if not self.steps:
            return None

        start_index = min(max(0, preferred_start), len(self.steps))
        ordered_indices = [
            *range(start_index, len(self.steps)),
            *range(0, start_index),
        ]

        for index in ordered_indices:
            if self.steps[index].status != StepStatus.PENDING:
                continue

            self.steps[index].status = StepStatus.IN_PROGRESS
            return index

        return None

    def update_step(self, index: int, status: StepStatus) -> None:
        """Change one step and advance progress after completion"""
        if index not in range(len(self.steps)):
            raise IndexError(f"Plan step index {index} is out of range")

        if status == StepStatus.IN_PROGRESS:
            for other_index, step in enumerate(self.steps):
                if other_index != index and step.status == StepStatus.IN_PROGRESS:
                    step.status = StepStatus.PENDING

        self.steps[index].status = status

        if status in (StepStatus.DONE, StepStatus.SKIPPED):
            self.ensure_progress(preferred_start=index + 1)

    def add_step(
        self,
        title: str,
        *,
        index: int | None = None,
        status: StepStatus = StepStatus.PENDING,
    ) -> None:
        """Insert one step while preserving a single active step"""
        step = PlanStep(title=title, status=status)

        if index is None:
            self.steps.append(step)
            inserted_index = len(self.steps) - 1
        else:
            if index not in range(len(self.steps) + 1):
                raise IndexError(f"Plan insertion index {index} is out of range")

            self.steps.insert(index, step)
            inserted_index = index

        if status != StepStatus.IN_PROGRESS:
            return

        for other_index, other_step in enumerate(self.steps):
            if other_index != inserted_index and other_step.status == StepStatus.IN_PROGRESS:
                other_step.status = StepStatus.PENDING

    def remove_step(self, index: int) -> None:
        """Remove one step and advance progress when required"""
        if index not in range(len(self.steps)):
            raise IndexError(f"Plan step index {index} is out of range")

        current_index = self.current_step_index
        self.steps.pop(index)
        has_active_step = any(step.status == StepStatus.IN_PROGRESS for step in self.steps)

        if current_index == index or not has_active_step:
            self.ensure_progress(preferred_start=min(index, len(self.steps)))

    @property
    def total(self) -> int:
        """Return the number of steps"""
        return len(self.steps)

    @property
    def done_count(self) -> int:
        """Return the number of finished or skipped steps"""
        return sum(1 for step in self.steps if step.status in (StepStatus.DONE, StepStatus.SKIPPED))

    @property
    def current_step(self) -> PlanStep | None:
        """Return the active step or first pending step"""
        index = self.current_step_index

        if index is None:
            return None

        return self.steps[index]

    @property
    def current_step_index(self) -> int | None:
        """Return the active index or first pending index"""
        for index, step in enumerate(self.steps):
            if step.status == StepStatus.IN_PROGRESS:
                return index

        for index, step in enumerate(self.steps):
            if step.status == StepStatus.PENDING:
                return index

        return None

    @property
    def is_complete(self) -> bool:
        """Report whether every step is finished or skipped"""
        return self.total > 0 and self.done_count == self.total

    @property
    def progress_str(self) -> str:
        """Format completed and total step counts"""
        return f"{self.done_count}/{self.total}"

    def render_for_context(self) -> str:
        """Render the relevant step window for model context"""
        if not self.steps:
            return ""

        current_index = self.current_step_index

        if current_index is None:
            if self.is_complete:
                return f"Plan [{self.progress_str}] — complete"

            return ""

        status_icons = {
            StepStatus.PENDING: "[ ]",
            StepStatus.IN_PROGRESS: "[•]",
            StepStatus.DONE: "[✓]",
            StepStatus.SKIPPED: "[–]",
        }
        window_start = max(0, current_index - 1)
        window_end = min(len(self.steps), current_index + 2)
        lines = [f"Plan [{self.progress_str}]"]

        for index in range(window_start, window_end):
            step = self.steps[index]
            lines.append(f"  {index + 1}. {status_icons[step.status]} {step.title}")

        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class PlanCommand:
    """Store one schema-validated planning action and its input data"""

    action: str
    data: dict[str, object]


@dataclass(frozen=True, slots=True)
class PlanCommandResult:
    """Store the observable outcome of applying one planning action"""

    plan: Plan | None
    action: str
    focus_index: int | None
    message: str
    changed: bool


def plan_command_from_args(args: dict[str, object]) -> PlanCommand:
    """Construct one schema-validated planning command from tool arguments"""
    return PlanCommand(action=str(args["action"]), data=args)


def strip_plan_progress(text: str) -> str:
    """Remove echoed plan progress lines from response text"""
    # Matches a complete `Plan [N/M]` line with an optional completion suffix
    result = re.sub(
        pattern=r"^[ \t]*Plan \[\d+/\d+\](?:[ \t]+—[ \t]+complete\.?)?[ \t]*$\n?",
        repl="",
        string=text,
        flags=re.MULTILINE,
    )
    # Matches runs of three or more newline characters
    result = re.sub(pattern=r"\n{3,}", repl="\n\n", string=result)
    return result.strip()


def _step_index(plan: Plan, value: object) -> int | None:
    """Convert a one-based command index into an existing step index"""
    if not isinstance(value, int) or isinstance(value, bool):
        return None

    index = value - 1

    if index in range(len(plan.steps)):
        return index

    return None


def _insertion_index(plan: Plan, value: object) -> int | None:
    """Convert a one-based command index into an insertion index"""
    if not isinstance(value, int) or isinstance(value, bool):
        return None

    index = value - 1

    if index in range(len(plan.steps) + 1):
        return index

    return None


def _resolve_step_index(plan: Plan, data: dict[str, object]) -> int | None:
    """Resolve an update target by index, title, or current step"""
    if not plan.steps:
        return None

    if "index" in data:
        return _step_index(plan=plan, value=data["index"])

    title = data.get("title")

    if isinstance(title, str) and title.strip():
        normalized_title = title.strip().casefold()

        for index, step in enumerate(plan.steps):
            if normalized_title in step.title.casefold():
                return index

        return None

    return plan.current_step_index


def _update_items(data: dict[str, object]) -> list[dict[str, object]]:
    """Expand single and batch update data into a common sequence"""
    updates = data.get("updates")

    if isinstance(updates, list):
        items: list[dict[str, object]] = []

        for update in updates:
            if isinstance(update, dict):
                items.append(update)

        return items

    indices = data.get("index")

    if isinstance(indices, list):
        return [{**data, "index": index} for index in indices]

    return [data]


def _resolved_updates(
    plan: Plan,
    data: dict[str, object],
) -> list[tuple[int, StepStatus | None]] | None:
    """Resolve every update target and status through one atomic pipeline"""
    resolved: list[tuple[int, StepStatus | None]] = []

    for item in _update_items(data=data):
        index = _resolve_step_index(plan=plan, data=item)

        if index is None:
            return None

        resolved.append((index, _parse_status(value=item.get("status"))))

    return resolved


def _resolve_remove_index(plan: Plan, data: dict[str, object]) -> int | None:
    """Resolve a remove command target"""
    return _step_index(plan=plan, value=data.get("index"))


def apply_plan_command(plan: Plan | None, command: PlanCommand) -> PlanCommandResult:
    """Apply one command and return either its changed plan or a semantic error"""
    if command.action == "create":
        goal = command.data["goal"]
        steps = command.data["steps"]

        if not isinstance(goal, str) or not goal.strip():
            return PlanCommandResult(plan, command.action, None, "Plan goal must contain text", False)

        if not isinstance(steps, list):
            return PlanCommandResult(plan, command.action, None, "Plan steps must be a list", False)

        try:
            created = Plan(goal=goal.strip())
            created.set_steps(steps=steps)
        except (TypeError, ValueError) as error:
            return PlanCommandResult(plan, command.action, None, str(error), False)

        created.ensure_progress()
        return PlanCommandResult(
            created,
            command.action,
            created.current_step_index,
            f"Plan created with {created.total} steps",
            True,
        )

    if plan is None:
        return PlanCommandResult(None, command.action, None, "No active plan exists", False)

    if command.action == "update":
        updates = _resolved_updates(plan=plan, data=command.data)

        if not updates:
            return PlanCommandResult(plan, command.action, None, "Plan update did not resolve a step", False)

        for _, status in updates:
            if status is None:
                return PlanCommandResult(plan, command.action, None, "Plan update requires a valid status", False)

        for index, status in updates:
            plan.update_step(index=index, status=status)

        return PlanCommandResult(plan, command.action, updates[-1][0], "Plan updated", True)

    if command.action == "add_step":
        title = command.data["title"]

        if not isinstance(title, str) or not title.strip():
            return PlanCommandResult(plan, command.action, None, "Plan step title must contain text", False)

        status = _parse_status(value=command.data.get("status", StepStatus.PENDING.value))

        if status is None:
            return PlanCommandResult(plan, command.action, None, "Plan step status is invalid", False)

        if "index" in command.data:
            index = _insertion_index(plan=plan, value=command.data["index"])

            if index is None:
                return PlanCommandResult(plan, command.action, None, "Plan insertion index is out of range", False)
        else:
            index = len(plan.steps)

        plan.add_step(title=title.strip(), index=index, status=status)
        plan.ensure_progress(preferred_start=index)
        return PlanCommandResult(plan, command.action, index, "Plan step added", True)

    if command.action == "remove_step":
        index = _resolve_remove_index(plan=plan, data=command.data)

        if index is None:
            return PlanCommandResult(plan, command.action, None, "Plan removal index is out of range", False)

        plan.remove_step(index=index)
        return PlanCommandResult(plan, command.action, index, "Plan step removed", True)

    return PlanCommandResult(plan, command.action, None, "Plan action is invalid", False)


def plan_to_snapshot(plan: Plan) -> dict[str, object]:
    """Serialize a plan for replay storage"""
    return {
        "goal": plan.goal,
        "steps": [step.to_dict() for step in plan.steps],
    }


def _truncate_goal(goal: str, max_length: int = 60) -> str:
    """Normalize and truncate a goal for compact presentation"""
    normalized_goal = goal.replace("\n", " ").strip()

    if len(normalized_goal) > max_length:
        return f"{normalized_goal[: max_length - 1]}…"

    return normalized_goal


def render_plan_panel(
    plan: Plan,
    *,
    focus_index: int | None = None,
    full: bool = True,
    collapsed: bool = False,
    hint: str = "Ctrl+O",
) -> Group:
    """Render a plan as a Rich group"""
    indices = list(range(len(plan.steps)))

    if not full and plan.steps:
        if focus_index is None:
            focus_index = plan.current_step_index

        if focus_index is None:
            focus_index = 0

        focus_index = max(0, min(focus_index, len(plan.steps) - 1))

        if collapsed:
            indices = list(range(focus_index, min(len(plan.steps), focus_index + 2)))
        else:
            indices = list(
                range(
                    max(0, focus_index - 1),
                    min(len(plan.steps), focus_index + 2),
                )
            )

    if indices:
        last_visible_index = indices[-1]
    else:
        last_visible_index = -1

    status_styles = {
        StepStatus.PENDING: ("[ ]", "dim"),
        StepStatus.IN_PROGRESS: ("[•]", f"bold {t(role='info')}"),
        StepStatus.DONE: ("[✓]", t(role="success")),
        StepStatus.SKIPPED: ("[–]", f"dim {t(role='warning')}"),
    }
    lines = Text()

    for index in indices:
        step = plan.steps[index]
        icon, style = status_styles[step.status]

        if step.status == StepStatus.PENDING:
            number_style = "dim"
        else:
            number_style = style

        lines.append(text="   ")
        lines.append(text=f"{index + 1}. ", style=number_style)
        lines.append(text=f"{icon} ", style=style)

        if step.status == StepStatus.IN_PROGRESS:
            lines.append(text=step.title, style=f"bold {t(role='info')}")
        elif step.status == StepStatus.DONE:
            lines.append(text=step.title, style=t(role="success"))
        elif step.status == StepStatus.SKIPPED:
            lines.append(
                text=step.title,
                style=f"dim {t(role='warning')} strikethrough",
            )
        else:
            lines.append(text=step.title, style="dim")

        if index != last_visible_index:
            lines.append(text="\n")

    title = f"☷ Plan [{plan.progress_str}]"

    if plan.is_complete:
        title = f"{title} ✓"
        border_style = t(role="success")
    elif plan.current_step is not None:
        border_style = t(role="info")
    else:
        border_style = f"dim {t(role='info')}"

    header = Text()
    header.append(text=title, style=f"bold {border_style}")
    subtitle = _truncate_goal(goal=plan.goal)

    if subtitle:
        header.append(text=f"  {subtitle}", style="dim")

    header.append(text=f"  {hint}", style="dim")
    return Group(header, lines)


def _render_plan_markdown(plan: Plan) -> str:
    """Serialize a plan into its persisted Markdown format"""
    status_icons = {
        StepStatus.PENDING: "⧖",
        StepStatus.IN_PROGRESS: "↻",
        StepStatus.DONE: "✓",
        StepStatus.SKIPPED: "»",
    }
    lines = [
        f"# Plan: {plan.goal}",
        "",
        f"Progress: {plan.done_count}/{plan.total}",
        "",
    ]

    for index, step in enumerate(plan.steps):
        lines.append(f"{index + 1}. {status_icons[step.status]} {step.title}")

    lines.append("")
    return "\n".join(lines)


def _parse_plan_markdown(text: str) -> Plan | None:
    """Parse a persisted plan from Markdown"""
    lines = text.strip().splitlines()

    if not lines:
        return None

    goal = ""

    for line in lines:
        if line.startswith("# Plan: "):
            goal = line.removeprefix("# Plan: ").strip()
            break

    if not goal:
        return None

    icon_statuses = {
        "⧖": StepStatus.PENDING,
        "↻": StepStatus.IN_PROGRESS,
        "✓": StepStatus.DONE,
        "»": StepStatus.SKIPPED,
    }
    # Matches a numbered Markdown step with one icon token and a non-empty title
    step_pattern = re.compile(pattern=r"^(\d+)\.\s+(\S+)\s+(.+)$")
    steps: list[PlanStep] = []

    for line in lines:
        match = step_pattern.match(string=line)

        if match is None:
            continue

        icon = match.group(2)

        if icon not in icon_statuses:
            raise ValueError(f"Persisted plan contains unsupported status icon {icon!r}")

        steps.append(
            PlanStep(
                title=match.group(3).strip(),
                status=icon_statuses[icon],
            )
        )

    if not steps:
        return None

    return Plan(goal=goal, steps=steps)


def _plan_path(plan_dir: str) -> Path:
    """Return the persisted plan path for a directory"""
    return Path(plan_dir) / ".plan.md"


def save_plan_file(plan: Plan, plan_dir: str) -> None:
    """Persist a plan atomically"""
    atomic_write_text(
        path=_plan_path(plan_dir=plan_dir),
        text=_render_plan_markdown(plan=plan),
    )


def load_plan_file(plan_dir: str) -> Plan | None:
    """Load a persisted plan when present"""
    path = _plan_path(plan_dir=plan_dir)

    if not path.is_file():
        return None

    return _parse_plan_markdown(text=path.read_text(encoding="utf-8"))


def delete_plan_file(plan_dir: str) -> None:
    """Delete a persisted plan when present"""
    _plan_path(plan_dir=plan_dir).unlink(missing_ok=True)
