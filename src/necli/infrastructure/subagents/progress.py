from __future__ import annotations

import asyncio
from pathlib import Path

from necli.application.agent.subagents.format import format_subagent_block
from necli.core.models.subagents import SubagentResult
from necli.infrastructure.configuration.paths import safe_child_path


class ProgressRepository:
    """Persist scratch files for one subagent run"""

    def __init__(self, run_directory: str | Path) -> None:
        """Store paths and create the lock for progress log writes"""
        self.run_directory = Path(run_directory)
        self.progress_path = self.run_directory / "progress.md"
        self.shared_path = self.run_directory / "shared.md"
        self._lock = asyncio.Lock()

    def initialize(self, *, total: int) -> None:
        """Create the progress log and dedicated worker result directory"""
        self.run_directory.mkdir(parents=True, exist_ok=True)
        (self.run_directory / "results").mkdir(parents=True, exist_ok=True)
        self.progress_path.write_text(
            f"# Subagent progress ({total} tasks)\n\n"
            "Each subagent is appended here the moment it finishes\n\n",
            encoding="utf-8",
        )


    async def append(self, *, result: SubagentResult, total: int) -> None:
        """Append a completed subagent result to the progress log"""
        block = format_subagent_block(result=result, total=total)

        async with self._lock:
            (self.run_directory / "results" / f"{result.task_index + 1}.md").write_text(
                block + "\n", encoding="utf-8",
            )
            with self.progress_path.open("a", encoding="utf-8") as stream:
                stream.write(block + "\n\n")


class ProgressStoreFactory:
    """Create repository-owned progress stores for run identifiers"""

    def __init__(self, *, root: Path) -> None:
        """Store the scratch root without creating files"""
        self.root = root

    def __call__(self, *, run_id: str) -> ProgressRepository:
        """Resolve a safe run directory and construct its store"""
        directory = safe_child_path(base=self.root, name=run_id)

        if directory is None:
            raise ValueError(f"Invalid run identifier: {run_id!r}")

        return ProgressRepository(run_directory=directory)
