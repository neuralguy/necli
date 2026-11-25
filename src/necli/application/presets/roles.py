from necli.core.models.workspace import AgentPreset


def validate_preset(preset: AgentPreset) -> AgentPreset:
    """Require a profile to use one fixed role without changing its contract"""
    if preset.name not in {"scout", "implement", "verify", "merge"}:
        raise ValueError(f"Unknown agent role: {preset.name}")

    if preset.base != preset.name:
        raise ValueError(f"Agent profile {preset.name}: base must match its role")

    return preset
