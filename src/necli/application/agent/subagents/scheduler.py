from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from necli.application.agent.subagents.changes import changed_block
from necli.core.models.subagents import SubagentResult, SubagentTask

MIN_SUBAGENT_NETWORK_TIMEOUT = 180


def subagent_budgets(task_count: int) -> tuple[int, float]:
    """Return the context-token and wall-clock budgets for a run of the given size"""
    if task_count <= 1:
        return 500_000, 3600.0

    return 1_000_000, 7200.0


@dataclass(frozen=True, slots=True)
class TaskGraph:
    """Store zero-based dependencies for every task in an execution"""

    dependencies: tuple[frozenset[int], ...]
    phases: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class TaskWave:
    """Store zero-based indexes for tasks that may execute concurrently"""

    task_indexes: tuple[int, ...]


class SubagentScheduler:
    """Validate subagent task dependencies and derive execution order"""

    def waves(self, graph: TaskGraph) -> tuple[TaskWave, ...]:
        """Group graph tasks into dependency-respecting concurrent waves"""
        completed: set[int] = set()
        remaining = set(range(len(graph.dependencies)))
        waves: list[TaskWave] = []

        while remaining:
            earliest_phase = min(graph.phases[index] for index in remaining) if graph.phases else 0
            ready = tuple(
                index
                for index in sorted(remaining)
                if graph.dependencies[index] <= completed
                and (not graph.phases or graph.phases[index] == earliest_phase)
            )

            if not ready:
                nodes = ", ".join(str(index + 1) for index in sorted(remaining))
                raise ValueError(f"dependency cycle among task(s): {nodes}")

            waves.append(TaskWave(task_indexes=ready))
            completed.update(ready)
            remaining.difference_update(ready)

        return tuple(waves)

    def build_graph(self, tasks: Sequence[SubagentTask]) -> TaskGraph:
        """Validate task dependencies and create a graph"""
        count = len(tasks)
        dependencies: list[frozenset[int]] = []
        errors: list[str] = []

        for index, task in enumerate(tasks):
            valid: set[int] = set()

            for raw_dependency in task.depends_on:
                try:
                    dependency_number = int(raw_dependency)
                except (TypeError, ValueError):
                    errors.append(
                        f"task {index + 1}: depends_on contains non-integer {raw_dependency!r}"
                    )
                    continue

                dependency = dependency_number - 1

                if dependency == index:
                    errors.append(f"task {index + 1}: depends_on references itself")
                elif not 0 <= dependency < count:
                    errors.append(
                        f"task {index + 1}: depends_on references missing task {dependency_number}"
                    )
                else:
                    valid.add(dependency)

            dependencies.append(frozenset(valid))

        if errors:
            raise ValueError("; ".join(errors))

        graph = TaskGraph(dependencies=tuple(dependencies), phases=tuple(task.phase_index for task in tasks))
        self.waves(graph=graph)
        return graph

    def dependency_context(
        self,
        task: SubagentTask,
        results: dict[int, SubagentResult],
        tasks: Sequence[SubagentTask] | None = None,
    ) -> str:
        """Format completed predecessor results for a task prompt"""
        parts: list[str] = []

        for dependency_number in task.depends_on:
            index = int(dependency_number) - 1
            result = results.get(index)

            if result is None:
                continue

            source_role = tasks[index].role if tasks is not None else ""
            body = (result.response or result.error or "").strip()
            header = (
                f"--- Subagent {index + 1} ({source_role}) status: {result.status} ---"
                if tasks is not None else f"--- Subagent {index + 1} result ---"
            )
            segments = [header, body or "No final response."]
            if tasks is not None and tasks[index].acceptance:
                segments.append("Acceptance criteria:\n" + "\n".join(f"- {item}" for item in tasks[index].acceptance))

            if result.changed_ranges:
                segments.append(changed_block(result.changed_ranges))
            elif result.files_changed:
                segments.append("Changed files: " + ", ".join(result.files_changed))
            parts.append("\n".join(segments))

        return "\n\n".join(parts)
