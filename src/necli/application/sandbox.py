from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from necli.core.ports.settings import SettingsPort


class SandboxMode(str, Enum):
    """Select the directories available to agent tools"""

    ALL = "all"
    WORKSPACE = "workspace"
    CUSTOM = "custom"


def parse_sandbox_directories(*, text: str, workspace: Path) -> tuple[Path, ...]:
    """Resolve a semicolon-separated list of existing directories against the workspace"""
    directories = []

    for raw in text.split(";"):
        if not raw.strip():
            continue

        directory = (workspace / Path(raw.strip()).expanduser()).resolve(strict=True)

        if not directory.is_dir():
            raise ValueError(str(directory))

        directories.append(directory)

    if not directories:
        raise ValueError("No directories specified")

    return tuple(dict.fromkeys(directories))


@dataclass(frozen=True, slots=True)
class SandboxSettings:
    """Store a sandbox mode and its configured absolute directory list"""

    mode: SandboxMode
    directories: tuple[Path, ...] = ()

    @classmethod
    def load(cls, *, settings: SettingsPort) -> SandboxSettings:
        """Read the saved policy, rejecting malformed settings instead of granting access"""
        saved = settings.get(key="sandbox", default=None)

        if saved is None:
            return cls(mode=SandboxMode.ALL)

        if not isinstance(saved, dict):
            raise ValueError("Invalid sandbox settings")

        mode = SandboxMode(saved.get("mode"))
        directories = saved.get("directories", [])

        if not isinstance(directories, list) or any(
            not isinstance(directory, str) or not Path(directory).is_absolute() or ".." in Path(directory).parts
            for directory in directories
        ) or (mode is SandboxMode.CUSTOM and not directories):
            raise ValueError("Invalid sandbox directory list")

        return cls(mode=mode, directories=tuple(Path(directory) for directory in directories))

    def save(self, *, settings: SettingsPort) -> None:
        """Persist the mode and directory list together"""
        settings.set_value(key="sandbox", value={"mode": self.mode.value, "directories": [str(path) for path in self.directories]})

    def roots(self, *, workspace: Path) -> tuple[Path, ...] | None:
        """Return permitted roots or None when there is no filesystem restriction"""
        if self.mode is SandboxMode.ALL:
            return None

        if self.mode is SandboxMode.WORKSPACE:
            return (workspace.resolve(strict=True),)

        return tuple(path for path in self.directories if path.is_dir() and path.resolve() == path)
