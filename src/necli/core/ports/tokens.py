from typing import Protocol


class TokenCounter(Protocol):
    """Count text without exposing tokenizer implementations"""

    def count(self, *, text: str, model: str = "") -> int:
        """Return the token count for text and an optional model"""
