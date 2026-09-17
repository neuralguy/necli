"""Schedule dependency-linked subagent tasks into executable waves

Classes:
    TaskGraph - Stores zero-based dependencies for every task in an execution
    TaskWave - Stores the zero-based indexes that may execute concurrently
    SubagentScheduler - Validates task dependencies, creates execution waves, and formats predecessor results
        waves - Groups graph tasks into dependency-respecting concurrent waves
        build_graph - Validates task dependencies and creates a graph
        dependency_context - Formats completed predecessor results for a task prompt

Functions:
    subagent_budgets - Returns the context and wall-clock budgets for a run size
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from agent.subagents.models import SubagentResult, SubagentTask


def subagent_budgets(task_count: int) -> tuple[int, float]:
    """Return the context-token and wall-clock budgets for a run of the given size"""
    if task_count <= 1:
        return 500_000, 3600.0  # Single subagent: 500k tokens, one hour in seconds

    return 1_000_000, 7200.0  # Phased run: 1M tokens, two hours in seconds


@dataclass(frozen=True, slots=True)
class TaskGraph:
    """Store zero-based dependencies for every task in an execution"""

    dependencies: tuple[frozenset[int], ...]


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
            ready = tuple(
                index
                for index in sorted(remaining)
                if graph.dependencies[index] <= completed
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

        graph = TaskGraph(dependencies=tuple(dependencies))
        self.waves(graph=graph)
        return graph

    def dependency_context(
        self,
        task: SubagentTask,
        results: dict[int, SubagentResult],
        max_chars: int = 12000,
    ) -> str:
        """Format completed predecessor results for a task prompt"""
        parts: list[str] = []

        for dependency_number in task.depends_on:
            index = int(dependency_number) - 1
            result = results.get(index)

            if result is None:
                continue

            body = (result.response or result.error or "").strip()

            if not body:
                continue

            if len(body) > max_chars:
                half = max(1, max_chars // 2)
                omitted = len(body) - half * 2
                body = (
                    body[:half]
                    + f"\n...[DEPENDENCY OUTPUT TRUNCATED: {omitted} chars omitted]...\n"
                    + body[-half:]
                )

            parts.append(f"--- Subagent {index + 1} result ---\n{body}")

        return "\n\n".join(parts)
