from typing import Protocol


class ResultCachePort(Protocol):
    """Store and retrieve full tool output for one run"""

    def close(self) -> None:
        """Release owned result storage"""

    def store(self, *, text: str) -> str:
        """Store text and return its result identifier"""

    def get(self, *, result_id: str) -> str | None:
        """Retrieve text or report an unknown identifier"""
