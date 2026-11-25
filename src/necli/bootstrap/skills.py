from necli.application.skills.service import SkillService
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.skills import SkillRepository
from necli.resources.prompts import skills as skill_formatter


def create_skill_service(*, repository: SkillRepository, diagnostics: DiagnosticSink) -> SkillService:
    """Build the run-scoped skill service"""
    return SkillService(repository=repository, formatter=skill_formatter, diagnostics=diagnostics)
