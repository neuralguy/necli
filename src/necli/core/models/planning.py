from dataclasses import dataclass, field
from enum import Enum
from typing import TypedDict


class PlanStepSnapshot(TypedDict):
    """Describe a serialized step"""

    title: str
    status: str


class PlanSnapshot(TypedDict):
    """Describe a serialized plan"""

    goal: str
    steps: list[PlanStepSnapshot]


class StepStatus(str, Enum):
    """Define step lifecycle states"""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    SKIPPED = "skipped"


def parse_status(*, value: object) -> StepStatus | None:
    """Convert persisted status to its enum"""
    if not isinstance(value, str):
        return None

    try:
        return StepStatus(value=value)
    except ValueError:
        return None


@dataclass(slots=True)
class PlanStep:
    """Store a step title and status"""

    title: str
    status: StepStatus = StepStatus.PENDING

    def to_dict(self) -> PlanStepSnapshot:
        """Serialize a step"""
        return {"title": self.title, "status": self.status.value}

    @classmethod
    def from_dict(cls, data: dict) -> "PlanStep":
        """Restore a step"""
        title = data.get("title")

        if not isinstance(title, str) or not title.strip():
            raise ValueError("Plan step title must contain text")

        status = parse_status(value=data.get("status", StepStatus.PENDING.value))

        if status is None:
            raise ValueError("Plan step status is invalid")

        return cls(title=title.strip(), status=status)


@dataclass(slots=True)
class Plan:
    """Own ordered execution steps"""

    goal: str
    steps: list[PlanStep] = field(default_factory=list)

    def set_steps(self, steps: list[object]) -> None:
        """Replace steps from mappings"""
        parsed_steps = []

        for step in steps:
            if not isinstance(step, dict):
                raise TypeError("Plan steps must be objects")

            parsed_steps.append(PlanStep.from_dict(data=step))

        self.steps = parsed_steps

    def ensure_progress(self, preferred_start: int = 0) -> int | None:
        """Select one active step"""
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

        for index in [*range(start_index, len(self.steps)), *range(0, start_index)]:
            if self.steps[index].status != StepStatus.PENDING:
                continue

            self.steps[index].status = StepStatus.IN_PROGRESS
            return index

        return None

    def update_step(self, index: int, status: StepStatus) -> None:
        """Update status and advance progress"""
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
        self, title: str, *, index: int | None = None, status: StepStatus = StepStatus.PENDING
    ) -> None:
        """Insert a step"""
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
        """Remove a step and advance progress"""
        if index not in range(len(self.steps)):
            raise IndexError(f"Plan step index {index} is out of range")

        current_index = self.current_step_index
        self.steps.pop(index)
        has_active_step = any(step.status == StepStatus.IN_PROGRESS for step in self.steps)

        if current_index == index or not has_active_step:
            self.ensure_progress(preferred_start=min(index, len(self.steps)))

    @property
    def total(self) -> int:
        """Count steps"""
        return len(self.steps)

    @property
    def done_count(self) -> int:
        """Count completed steps"""
        return sum(1 for step in self.steps if step.status in (StepStatus.DONE, StepStatus.SKIPPED))

    @property
    def current_step(self) -> PlanStep | None:
        """Select the current step"""
        index = self.current_step_index

        if index is None:
            return None

        return self.steps[index]

    @property
    def current_step_index(self) -> int | None:
        """Select the current index"""
        for index, step in enumerate(self.steps):
            if step.status == StepStatus.IN_PROGRESS:
                return index

        for index, step in enumerate(self.steps):
            if step.status == StepStatus.PENDING:
                return index

        return None

    @property
    def is_complete(self) -> bool:
        """Report completion"""
        return self.total > 0 and self.done_count == self.total

    @property
    def progress_str(self) -> str:
        """Format progress"""
        return f"{self.done_count}/{self.total}"

    def render_for_context(self) -> str:
        """Format model context"""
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
        lines = [f"Plan [{self.progress_str}]"]

        for index in range(max(0, current_index - 1), min(len(self.steps), current_index + 2)):
            step = self.steps[index]
            lines.append(f"  {index + 1}. {status_icons[step.status]} {step.title}")

        return "\n".join(lines)


def plan_to_snapshot(plan: Plan) -> PlanSnapshot:
    """Serialize a plan"""
    return {"goal": plan.goal, "steps": [step.to_dict() for step in plan.steps]}
