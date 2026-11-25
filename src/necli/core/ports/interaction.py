from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from necli.core.models.interaction import PollAnswer, PollRequest


class UserInteractionPort(Protocol):
    """Defines asynchronous user interaction"""

    async def poll(self, request: PollRequest) -> Sequence[PollAnswer]:
        """Collects answers to a poll request"""


class FileDeliveryPort(Protocol):
    """Deliver local files through the active frontend"""

    def can_send_files(self) -> bool:
        """Report whether the frontend can deliver files now"""

    async def send_files(self, *, paths: list[Path], as_photo: bool) -> list[int]:
        """Deliver one document or a batch of photos and return the confirmed message IDs in order"""
