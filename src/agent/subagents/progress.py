"""Persists progress and shared notes for subagent runs.

Classes:
    ProgressRepository - Creates run scratch files and serializes completed subagent results
        __init__ - Stores the run paths and creates the append lock
        initialize - Creates the initial progress log and shared scratchpad
        append - Adds one completed subagent result to the progress log
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from agent.subagents.format import format_subagent_block
from agent.subagents.models import SubagentResult
from config.i18n import plural


class ProgressRepository:
    """Persist scratch files for one subagent run"""

    def __init__(self, run_directory: str | Path) -> None:
        """Store paths and create the lock for progress log writes"""
        self.run_directory = Path(run_directory)
        self.progress_path = self.run_directory / "progress.md"
        self.shared_path = self.run_directory / "shared.md"
        self._lock = asyncio.Lock()

    def initialize(self, total: int) -> None:
        """Create the initial progress log and shared scratchpad"""
        self.run_directory.mkdir(parents=True, exist_ok=True)
        self.progress_path.write_text(
            f"# Subagent progress ({total} {plural(total, 'task', 'tasks')})\n\n"
            "Each subagent is appended here the moment it finishes.\n\n",
            encoding="utf-8",
        )
        if not self.shared_path.exists():
            self.shared_path.write_text(
                "# Shared scratchpad\n\nSubagents append contracts and decisions here.\n",
                encoding="utf-8",
            )

    async def append(self, result: SubagentResult, total: int) -> None:
        """Append a completed subagent result to the progress log"""
        block = format_subagent_block(result=result, total=total)

        async with self._lock:
            with self.progress_path.open("a", encoding="utf-8") as stream:
                stream.write(block + "\n\n")
