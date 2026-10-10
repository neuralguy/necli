from collections.abc import Sequence
from typing import Protocol

from necli.core.models.prompts import UserPrompt


class UserPromptRepository(Protocol):
    """Read and manage named role prompts"""

    def list_user_prompts(self) -> Sequence[UserPrompt]:
        """List saved role prompts"""

    def get_active_user_prompt(self) -> UserPrompt | None:
        """Read the selected role prompt"""

    def create_user_prompt(self, *, name: str, text: str = "") -> UserPrompt:
        """Create one named role prompt"""

    def select_user_prompt(self, *, name: str) -> None:
        """Select a saved role prompt"""

    def delete_user_prompt(self, *, name: str) -> None:
        """Delete one named role prompt"""

    def update_user_prompt(self, *, name: str, text: str) -> UserPrompt:
        """Update one existing named role prompt"""
