from dataclasses import dataclass
from pathlib import Path

from necli.core.models.planning import Plan, StepStatus
from necli.core.ports.plans import PlanRepository


@dataclass(frozen=True, slots=True)
class PlanCommand:
    """Store validated planning arguments"""

    action: str
    data: dict[str, object]


@dataclass(frozen=True, slots=True)
class PlanCommandResult:
    """Store a command outcome"""

    plan: Plan | None
    action: str
    focus_index: int | None
    message: str
    changed: bool


def plan_command_from_args(args: dict[str, object]) -> PlanCommand:
    """Map schema-validated arguments"""
    return PlanCommand(action=str(args["action"]), data=args)


def strip_plan_progress(text: str) -> str:
    """Remove echoed progress lines"""
    lines = []

    for line in text.splitlines():
        candidate = line.strip().removesuffix(" — complete").removesuffix(" — complete.")

        if candidate.startswith("Plan [") and candidate.endswith("]"):
            counts = candidate[6:-1].split("/")

            if len(counts) == 2 and all(count.isdecimal() for count in counts):
                continue

        lines.append(line)

    result = "\n".join(lines)

    while "\n\n\n" in result:
        result = result.replace("\n\n\n", "\n\n")

    return result.strip()


def apply_plan_command(plan: Plan | None, command: PlanCommand) -> PlanCommandResult:
    """Apply a semantic plan mutation"""
    data = command.data
    action = command.action

    if action == "create":
        goal = data["goal"].strip()

        if not goal:
            return PlanCommandResult(
                plan=plan,
                action=action,
                focus_index=None,
                message="Plan goal must contain text",
                changed=False,
            )

        try:
            created = Plan(goal=goal)
            created.set_steps(steps=data["steps"])
        except ValueError as error:
            return PlanCommandResult(
                plan=plan, action=action, focus_index=None, message=str(error), changed=False
            )

        plan = created
        plan.ensure_progress()
        return PlanCommandResult(
            plan=plan,
            action=action,
            focus_index=plan.current_step_index,
            message=f"Plan created with {plan.total} steps",
            changed=True,
        )

    if plan is None:
        return PlanCommandResult(
            plan=None,
            action=action,
            focus_index=None,
            message="No active plan exists",
            changed=False,
        )

    focus = None

    if action == "update":
        if isinstance(data.get("updates"), list):
            updates = data["updates"]
        else:
            indices = data.get("index")

            if isinstance(indices, list):
                updates = [{**data, "index": index} for index in indices]
            else:
                updates = [data]

        resolved = []

        for item in updates:
            index = plan.current_step_index

            if "index" in item:
                index = item["index"] - 1
            elif "title" in item:
                title = item["title"].strip().casefold()

                if title:
                    index = None

                    for candidate, step in enumerate(plan.steps):
                        if title in step.title.casefold():
                            index = candidate
                            break

            if index is None or index not in range(plan.total):
                return PlanCommandResult(
                    plan=plan,
                    action=action,
                    focus_index=None,
                    message="Plan update did not resolve a step",
                    changed=False,
                )

            resolved.append((index, StepStatus(value=item["status"])))

        if not resolved:
            return PlanCommandResult(
                plan=plan,
                action=action,
                focus_index=None,
                message="Plan update did not resolve a step",
                changed=False,
            )

        for index, status in resolved:
            plan.update_step(index=index, status=status)
            focus = index

        message = "Plan updated"
    elif action == "add_step":
        focus = data.get("index", plan.total + 1) - 1

        if focus not in range(plan.total + 1):
            return PlanCommandResult(
                plan=plan,
                action=action,
                focus_index=None,
                message="Plan insertion index is out of range",
                changed=False,
            )

        title = data["title"].strip()

        if not title:
            return PlanCommandResult(
                plan=plan,
                action=action,
                focus_index=None,
                message="Plan step title must contain text",
                changed=False,
            )

        plan.add_step(
            title=title, index=focus, status=StepStatus(value=data.get("status", "pending"))
        )
        plan.ensure_progress(preferred_start=focus)
        message = "Plan step added"
    elif action == "remove_step":
        focus = data["index"] - 1

        if focus not in range(plan.total):
            return PlanCommandResult(
                plan=plan,
                action=action,
                focus_index=None,
                message="Plan removal index is out of range",
                changed=False,
            )

        plan.remove_step(index=focus)
        message = "Plan step removed"
    else:
        return PlanCommandResult(
            plan=plan,
            action=action,
            focus_index=None,
            message="Plan action is invalid",
            changed=False,
        )

    return PlanCommandResult(
        plan=plan, action=action, focus_index=focus, message=message, changed=True
    )


class PlanService:
    """Own a run plan and its repository"""

    def __init__(self, *, repository: PlanRepository):
        """Store the repository and initialize state"""
        self.repository = repository
        self.plan: Plan | None = None

    def load(self) -> Plan | None:
        """Restore the active plan"""
        self.plan = self.repository.load()
        return self.plan

    def relocate(self, *, directory: Path) -> None:
        """Rebind persistence when the run replaces its session"""
        self.repository = self.repository.for_location(directory=directory)
        self.plan = None

    def apply(self, *, command: PlanCommand) -> PlanCommandResult:
        """Apply and persist a command"""
        result = apply_plan_command(plan=self.plan, command=command)

        if result.changed:
            self.plan = result.plan

            if self.plan.is_complete:
                self.repository.delete()
            else:
                self.repository.save(plan=self.plan)

        return result
