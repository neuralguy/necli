from necli.core.models.workspace import AgentPreset


def validate_preset(preset: AgentPreset) -> AgentPreset:
    """Require user roles to inherit a supported worker contract"""
    if preset.base not in {"scout", "implement", "verify"}:
        raise ValueError(f"Unknown base role: {preset.base}")

    if preset.name in {"scout", "implement", "verify", "merge"}:
        raise ValueError(f"System role is read-only: {preset.name}")

    return preset
