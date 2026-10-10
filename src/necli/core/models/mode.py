from enum import Enum


class AgentMode(str, Enum):
    """Names the operating modes selected when an agent run is created"""

    AGENT = "agent"
    PLANNING = "planning"
    SWARM = "swarm"
