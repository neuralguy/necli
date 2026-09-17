"""Defines application errors for the agent state machine.

Classes:
    AgentError - Provides the base class for agent application errors
        TurnStateError - Signals an invalid agent-turn state transition
"""


class AgentError(Exception):
    """Provides the base class for agent application errors"""


class TurnStateError(AgentError):
    """Signals an invalid agent-turn state transition"""
