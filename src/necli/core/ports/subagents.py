from pathlib import Path
from typing import Protocol

from necli.core.models.subagents import SubagentResult


class SubagentStore(Protocol):
    """Own scratch paths and completed task progress for one run"""

    run_directory: Path
    progress_path: Path
    shared_path: Path

    def initialize(self, *, total: int) -> None:
        """Create progress and shared scratch files"""

    async def append(self, *, result: SubagentResult, total: int) -> None:
        """Append one completed result"""


class SubagentStoreFactory(Protocol):
    """Create scratch persistence for one run identifier"""

    def __call__(self, *, run_id: str) -> SubagentStore:
        """Return a store with repository-owned paths"""
