class AgentError(Exception):
    """Provides the base class for agent application errors"""


class TurnStateError(AgentError):
    """Signals an invalid agent-turn state transition"""
