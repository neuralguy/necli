from pathlib import Path
from typing import Protocol

from necli.core.models.planning import Plan


class PlanRepository(Protocol):
    """Persist the active plan"""

    def for_location(self, *, directory: Path) -> "PlanRepository":
        """Create persistence for a replacement run location"""
        ...

    def load(self) -> Plan | None:
        """Restore a plan"""
        ...

    def save(self, *, plan: Plan) -> None:
        """Store a plan"""
        ...

    def delete(self) -> None:
        """Remove the completed plan"""
        ...
