from pathlib import Path
from typing import cast

from necli.core.models.prompts import UserPrompt
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.configuration.paths import safe_child_path
from necli.infrastructure.persistence.atomic import atomic_write_text, lock_file


class FileUserPromptRepository:
    """Manage named role prompts and legacy migration"""

    def __init__(self, *, directory: Path, legacy_path: Path, settings: SettingsPort) -> None:
        """Store repository paths and selection settings without reading files"""
        self.directory = directory
        self.legacy_path = legacy_path
        self.settings = settings

    def _prompt_path(self, *, name: str) -> Path:
        """Resolve a validated prompt name inside the repository"""
        normalized = name.strip()
        path = safe_child_path(base=self.directory, name=f"{normalized}.md")

        if path is None or normalized in {"", ".", ".."}:
            raise ValueError("Invalid prompt name")

        return path

    def initialize(self) -> None:
        """Migrate a legacy role prompt into the named library"""

        if not self.legacy_path.exists():
            return

        text = self.legacy_path.read_text(encoding="utf-8").strip()

        if text:
            name = "default"
            path = self._prompt_path(name=name)
            suffix = 2

            while path.exists():
                name = f"default-{suffix}"
                path = self._prompt_path(name=name)
                suffix += 1

            atomic_write_text(path=path, text=f"{text}\n")

            if not self.settings.get(key="active_user_prompt", default=""):
                self.settings.set_value(key="active_user_prompt", value=name)

        self.legacy_path.unlink()

    def list_user_prompts(self) -> list[UserPrompt]:
        """List saved prompts as canonical prompt records"""
        prompts = []

        for path in sorted(self.directory.glob("*.md"), key=lambda item: item.name.casefold()):
            try:
                text = path.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                continue

            prompts.append(UserPrompt(name=path.stem, path=path, text=text))

        return prompts

    def get_active_user_prompt(self) -> UserPrompt | None:
        """Read the selected prompt when it exists"""
        name = cast(str, self.settings.get(key="active_user_prompt", default=""))

        if not name:
            return None

        path = self._prompt_path(name=name)

        try:
            text = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None

        return UserPrompt(name=path.stem, path=path, text=text)

    def create_user_prompt(self, *, name: str, text: str = "") -> UserPrompt:
        """Create and select a named prompt"""
        path = self._prompt_path(name=name)

        normalized = text.strip()
        saved_text = normalized

        if normalized:
            saved_text = f"{normalized}\n"

        with lock_file(path=self.directory / ".prompts.lock"):
            if path.exists():
                raise ValueError("Prompt already exists")

            atomic_write_text(path=path, text=saved_text)
            self.settings.set_value(key="active_user_prompt", value=path.stem)

        prompt = UserPrompt(name=path.stem, path=path, text=normalized)
        return prompt

    def select_user_prompt(self, *, name: str) -> None:
        """Select an existing prompt"""
        path = self._prompt_path(name=name)

        with lock_file(path=self.directory / ".prompts.lock"):
            if not path.exists():
                raise FileNotFoundError(path)

            self.settings.set_value(key="active_user_prompt", value=path.stem)

    def update_user_prompt(self, *, name: str, text: str) -> UserPrompt:
        """Update one existing prompt without changing its selection"""
        path = self._prompt_path(name=name)

        normalized = text.strip()
        saved_text = normalized

        if normalized:
            saved_text = f"{normalized}\n"

        with lock_file(path=self.directory / ".prompts.lock"):
            if not path.exists():
                raise FileNotFoundError(path)

            atomic_write_text(path=path, text=saved_text)
        return UserPrompt(name=path.stem, path=path, text=normalized)

    def delete_user_prompt(self, *, name: str) -> None:
        """Delete a shared prompt so selections of that name resolve to no role"""
        path = self._prompt_path(name=name)
        with lock_file(path=self.directory / ".prompts.lock"):
            path.unlink()
