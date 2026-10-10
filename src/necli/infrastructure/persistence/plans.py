from pathlib import Path

from necli.core.models.planning import Plan, PlanStep, StepStatus
from necli.infrastructure.persistence.atomic import atomic_write_text


class MarkdownPlanRepository:
    """Own one plan file location"""

    def __init__(self, *, directory: Path):
        """Store the plan directory"""
        self.directory = directory

    def for_location(self, *, directory: Path) -> "MarkdownPlanRepository":
        """Create independent persistence for a replacement session"""
        return MarkdownPlanRepository(directory=directory)

    def load(self) -> Plan | None:
        """Parse the persisted checklist"""
        path = self.directory / ".plan.md"

        if not path.is_file():
            return None

        goal = ""
        steps = []
        statuses = {
            "⧖": StepStatus.PENDING,
            "↻": StepStatus.IN_PROGRESS,
            "✓": StepStatus.DONE,
            "»": StepStatus.SKIPPED,
        }

        for line in path.read_text(encoding="utf-8").strip().splitlines():
            if line.startswith("# Plan: "):
                goal = line.removeprefix("# Plan: ").strip()
                continue

            parts = line.split(maxsplit=2)

            if len(parts) != 3 or not parts[0].endswith(".") or not parts[0][:-1].isdecimal():
                continue

            if parts[1] not in statuses:
                raise ValueError(f"Persisted plan contains unsupported status icon {parts[1]!r}")

            steps.append(PlanStep(title=parts[2].strip(), status=statuses[parts[1]]))

        if not goal or not steps:
            return None

        return Plan(goal=goal, steps=steps)

    def save(self, *, plan: Plan) -> None:
        """Atomically write the checklist"""
        icons = {
            StepStatus.PENDING: "⧖",
            StepStatus.IN_PROGRESS: "↻",
            StepStatus.DONE: "✓",
            StepStatus.SKIPPED: "»",
        }
        lines = [f"# Plan: {plan.goal}", "", f"Progress: {plan.done_count}/{plan.total}", ""]

        for index, step in enumerate(plan.steps):
            lines.append(f"{index + 1}. {icons[step.status]} {step.title}")

        lines.append("")
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path=self.directory / ".plan.md", text="\n".join(lines))

    def delete(self) -> None:
        """Remove the completed checklist"""
        (self.directory / ".plan.md").unlink(missing_ok=True)
