from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from necli.core.models.skills import SkillInfo, SkillSummary


class SkillRepository(Protocol):
    """Define skill listing, content access, and user skill CRUD"""

    @property
    def user_directory(self) -> Path:
        """Directory for newly created user skills (presentation hint only)."""
        ...

    def list(self) -> Sequence[SkillSummary]:
        """Lists available skill summaries"""

    def read(self, name: str) -> str:
        """Reads skill content by name"""

    def load(self, name: str) -> SkillInfo | None:
        """Loads a parsed skill by its canonical name"""

    def create(self, *, name: str, description: str, body: str) -> SkillInfo:
        """Writes and returns a new user skill"""

    def remove(self, *, name: str) -> bool:
        """Deletes a user skill and reports whether it existed"""

    def is_user(self, *, skill: SkillInfo) -> bool:
        """Reports whether a skill belongs to the user skill directory"""
