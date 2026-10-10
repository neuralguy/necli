from pathlib import Path

from necli.application.planning.service import PlanService
from necli.infrastructure.persistence.plans import MarkdownPlanRepository


def create_plan_service(*, directory: str | Path) -> PlanService:
    """Build Markdown persistence for a run-owned plan"""
    return PlanService(repository=MarkdownPlanRepository(directory=Path(directory)))
