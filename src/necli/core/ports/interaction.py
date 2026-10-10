from collections.abc import Sequence
from typing import Protocol

from necli.core.models.interaction import PollAnswer, PollRequest


class UserInteractionPort(Protocol):
    """Defines asynchronous user interaction"""

    async def poll(self, request: PollRequest) -> Sequence[PollAnswer]:
        """Collects answers to a poll request"""
