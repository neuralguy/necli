from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import Path

from necli.core.models.skills import SkillInfo, SkillSummary
from necli.core.ports.skills import SkillRepository
from necli.infrastructure.configuration import paths
from necli.infrastructure.configuration.frontmatter import parse_frontmatter
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import safe_child_path
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.infrastructure.plugins import FilesystemPluginManager

SKILL_FILENAME = "SKILL.md"


def _valid_windows_child_name(*, name: str) -> bool:
    """Reject child names invalid or ambiguous on Windows filesystems"""
    stripped = name.strip()

    if not stripped or name != stripped or name.endswith((".", " ")) or any(ord(char) < 32 for char in name):
        return False

    if any(char in '<>:"|?*' for char in stripped):
        return False

    stem = stripped.split(".", maxsplit=1)[0].casefold()
    return stem not in {"con", "prn", "aux", "nul", *(f"com{index}" for index in range(1, 10)), *(f"lpt{index}" for index in range(1, 10))}


class FilesystemSkillRepository(SkillRepository):
    """Own skill discovery, reading, and user skill CRUD"""

    def __init__(self) -> None:
        """Store the bundled and user skill directories"""
        self.bundled_dir = paths.resource_path("_bundle", "skills", "default")
        self.user_dir = paths.USER_SKILLS_DIR

    @property
    def user_directory(self) -> Path:
        """Expose the configured user skill location without directory mutation"""
        return self.user_dir

    def list(self) -> Sequence[SkillSummary]:
        """List available skill summaries"""
        return [
            SkillSummary(
                name=skill.name,
                description=skill.description,
                path=str(skill.path),
            )
            for skill in self._discover()
        ]

    def read(self, name: str) -> str:
        """Read skill content by name"""
        skill = self.load(name=name)

        if skill is None:
            return ""

        return skill.body

    def load(self, name: str) -> SkillInfo | None:
        """Load a parsed skill by its canonical name"""
        stripped = name.strip()

        for skill in self._discover():
            if skill.name == stripped:
                return skill

        return None

    def create(self, *, name: str, description: str, body: str) -> SkillInfo:
        """Write and return a new user skill"""
        self.user_dir.mkdir(parents=True, exist_ok=True)
        skill_directory = safe_child_path(base=self.user_dir, name=name)

        if skill_directory is None or not _valid_windows_child_name(name=name):
            raise ValueError(f"Invalid skill name: {name!r}")

        if os.name == "nt":
            for existing in self.user_dir.iterdir():
                if existing.name.casefold() == skill_directory.name.casefold() and existing.name != skill_directory.name:
                    raise ValueError(f"Skill name collides with existing name: {name!r}")

        if skill_directory.exists() and not skill_directory.is_dir():
            raise ValueError(f"Skill path is not a directory: {name!r}")

        skill_directory.mkdir(parents=True, exist_ok=True)
        safe_description = " ".join(description.splitlines()).strip()
        skill_text = (
            f"---\nname: {skill_directory.name}\ndescription: {safe_description}\n---\n\n"
            f"{body.rstrip()}\n"
        )
        atomic_write_text(
            path=skill_directory / SKILL_FILENAME,
            text=skill_text,
        )

        return self._load_skill_info(skill_dir=skill_directory)

    def remove(self, *, name: str) -> bool:
        """Delete a user skill and report whether it existed"""
        skill = self.load(name=name)

        if skill is None or not self.is_user(skill=skill):
            logger.warning(f"skill remove: user skill not found {name}")

            return False

        shutil.rmtree(path=skill.path)
        logger.info(f"skill remove: {name}")

        return True

    def is_user(self, *, skill: SkillInfo) -> bool:
        """Report whether a skill belongs to the user skill directory"""
        return skill.path.parent.resolve() == self.user_dir.expanduser().resolve()

    def _discover(self) -> list[SkillInfo]:
        """Return bundled and user skills with user definitions taking precedence"""
        skills_by_name: dict[str, SkillInfo] = {}
        skill_directories = (
            self.bundled_dir,
            self.user_dir,
        )

        for base_directory in skill_directories:
            if not base_directory.exists():
                continue

            for skill_directory in sorted(base_directory.iterdir()):
                if not (skill_directory / SKILL_FILENAME).is_file():
                    continue

                skill = self._load_skill_info(skill_dir=skill_directory)
                skills_by_name[skill.name] = skill

        for skill in FilesystemPluginManager().skills():
            skills_by_name[skill.name] = skill

        return sorted(skills_by_name.values(), key=lambda skill: skill.name)

    def _load_skill_info(self, skill_dir: Path) -> SkillInfo:
        """Parse one known skill directory into skill metadata"""
        text = (skill_dir / SKILL_FILENAME).read_text(encoding="utf-8")
        metadata, body = parse_frontmatter(text=text)
        name = metadata.get("name", skill_dir.name)
        description = metadata.get("description", "")
        stripped_body = body.strip()

        if not description and stripped_body:
            description = stripped_body.split("\n\n", maxsplit=1)[0][:200]

        return SkillInfo(
            name=name,
            description=description,
            path=skill_dir,
            body=stripped_body,
        )
