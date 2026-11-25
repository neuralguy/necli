from necli.application.presets.roles import validate_preset
from necli.core.models.workspace import AgentPreset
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

    def create(self, *, name: str, description: str, body: str, model: str | None = None, provider: str | None = None, base: str = "implement", effort: str = "default", tools: tuple[str, ...] | None = None) -> AgentPreset:
        """Write a user role with its execution settings"""
        validate_preset(preset=AgentPreset(name=name, description=description, body=body, base=base, model=model, provider=provider))
        return self.repository.create(name=name, description=description, body=body, model=model, provider=provider, base=base, effort=effort, tools=tools)

    def configure(self, *, name: str, model: str | None, effort: str, tools: tuple[str, ...] | None, check_rounds: int | None = None, provider: str | None = None) -> AgentPreset:
        """Change execution settings while preserving role instructions"""
        return self.repository.configure(name=name, model=model, effort=effort, tools=tools, check_rounds=check_rounds, provider=provider)

    def remove(self, *, name: str) -> bool:
        """Delete a preset by name"""
        return self.repository.remove(name=name)
