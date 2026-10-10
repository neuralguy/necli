from necli.application.presets.service import AgentPresetService
from necli.core.ports.workspace import AgentPresetRepository
from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository


def create_preset_repository() -> AgentPresetRepository:
    """Build the filesystem-backed agent preset repository"""

    return FilesystemAgentPresetRepository()


def create_preset_service() -> AgentPresetService:
    """Build the agent preset service"""

    return AgentPresetService(repository=create_preset_repository())
