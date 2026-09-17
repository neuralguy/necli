"""Provide the preset repository dependency for subagent orchestration.

Classes:
    PresetRepository - Loads presets for tasks launched by the subagent orchestrator
        load - Retrieves a preset by name
"""

from agent.agent_presets import AgentPreset, load_preset


class PresetRepository:
    """Load presets for subagent tasks"""

    def load(self, name: str) -> AgentPreset | None:
        """Retrieve a preset by name"""

        return load_preset(name=name)
