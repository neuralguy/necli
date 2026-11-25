from necli.core.models.workspace import AgentPreset
from necli.application.presets.roles import validate_preset
from necli.core.ports.workspace import AgentPresetRepository


class AgentPresetService:
    """Own preset listing, loading, and management operations"""

    def __init__(self, *, repository: AgentPresetRepository) -> None:
        """Store the preset repository"""
        self.repository = repository

    def list(self) -> list[AgentPreset]:
        """List available presets"""
        return list(self.repository.list())

    def load(self, name: str) -> AgentPreset | None:
        """Load a preset by name"""
        return self.repository.load(name=name)

    def create(self, *, name: str, description: str, body: str, model: str | None = None, base: str = "implement") -> AgentPreset:
        """Write and return a new preset"""
        validate_preset(preset=AgentPreset(name=name, description=description, body=body, base=base, model=model))
        return self.repository.create(name=name, description=description, body=body, model=model, base=name)

    def remove(self, *, name: str) -> bool:
        """Delete a preset by name"""
        return self.repository.remove(name=name)
