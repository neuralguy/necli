"""Defines services shared by the lifecycle of agent runs

Classes:
    ModelGateway - Defines creation and cleanup operations for run conversations
        open_conversation - Creates a conversation for a model selection
        close - Closes gateway resources
    AgentRuntime - Groups services shared by one or more agent runs
        close - Closes shared background and model gateway resources once
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from agent.conversation import ModelConversation
from agent.models import ModelSelection
from tools.runtime.background import BackgroundSupervisor


class ModelGateway(Protocol):
    """Defines the conversation factory and cleanup contract for a runtime"""

    def open_conversation(self, selection: ModelSelection) -> ModelConversation:
        """Create a conversation for the requested model selection"""
        ...

    async def close(self) -> None:
        """Close resources held by the gateway"""
        ...


@dataclass(slots=True)
class AgentRuntime:
    """Groups services shared by one or more agent runs"""

    model_gateway: ModelGateway
    background_supervisor: BackgroundSupervisor
    event_sink: object
    _closed: bool = field(default=False, init=False)

    async def close(self) -> None:
        """Close shared resources once after all runs have completed"""

        if self._closed:
            return

        self._closed = True
        self.background_supervisor.close()
        await self.model_gateway.close()
