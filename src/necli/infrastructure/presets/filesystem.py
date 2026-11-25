import shutil
from collections.abc import Sequence
from pathlib import Path

from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.infrastructure.configuration.frontmatter import parse_frontmatter
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import BASE_DIR, safe_child_path
from necli.core.models.workspace import AgentPreset
from necli.core.ports.workspace import AgentPresetRepository

PRESET_FILENAME = "AGENT.md"
RESERVED_ROLE_NAMES = frozenset({"scout", "implement", "verify", "merge"})
VALID_BASES = frozenset({"scout", "implement", "verify"})


class FilesystemAgentPresetRepository(AgentPresetRepository):
    """Own preset discovery and CRUD on disk"""

    def __init__(self, *, directory: Path | None = None) -> None:
        """Store the preset directory"""
        if directory is None:
            self._directory = BASE_DIR / "agents"
            self._bundled = Path(__file__).resolve().parents[2] / "resources" / "bundle" / "agents"
        else:
            self._directory = directory
            self._bundled = None

    @property
    def directory(self) -> Path:
        """Return the repository-owned preset directory"""
        return self._directory

    def list(self) -> Sequence[AgentPreset]:
        """List all readable preset directories ordered by name"""
        presets = []
        for location in (self._directory, self._bundled):
            if location is None or not location.is_dir():
                continue
            for preset_dir in sorted(location.iterdir()):
                if preset_dir.is_dir():
                    preset = self._load_info(preset_dir=preset_dir)
                    if preset is not None and preset.name not in RESERVED_ROLE_NAMES:
                        if not any(current.name == preset.name for current in presets):
                            presets.append(preset)
        return presets

    def load(self, name: str) -> AgentPreset | None:
        """Find a preset by its declared name or safe directory name"""
        if not name:
            return None

        normalized_name = name.strip()

        for preset in self.list():
            if preset.name == normalized_name:
                return preset

        preset_dir = safe_child_path(base=self._directory, name=normalized_name)

        if preset_dir is not None and preset_dir.is_dir():
            return self._load_info(preset_dir=preset_dir)

        return None

    def create(self, *, name: str, description: str, body: str, model: str | None = None, base: str = "implement") -> AgentPreset:
        """Write a normalized preset file and return its metadata"""
        self._directory.mkdir(parents=True, exist_ok=True)
        preset_dir = safe_child_path(base=self._directory, name=name)

        if preset_dir is None:
            raise ValueError(f"Invalid agent preset name: {name!r}")
        if name in RESERVED_ROLE_NAMES:
            raise ValueError(f"Reserved agent role name: {name}")
        if self._bundled is not None and (self._bundled / name / PRESET_FILENAME).is_file():
            raise ValueError(f"Bundled agent role already exists: {name}")

        if base not in VALID_BASES:
            raise ValueError(f"Invalid agent base role: {base!r}")
        preset_dir.mkdir(parents=True, exist_ok=True)
        normalized_description = " ".join(description.splitlines()).strip()
        normalized_model = None

        if model:
            normalized_model = " ".join(model.splitlines()).strip()

            if not normalized_model:
                normalized_model = None

        frontmatter = [
            f"name: {preset_dir.name}",
            f"description: {normalized_description}",
        ]

        if base != "implement":
            frontmatter.append(f"base: {base}")
        if normalized_model:
            frontmatter.append(f"model: {normalized_model}")

        normalized_body = body.strip()
        atomic_write_text(
            path=preset_dir / PRESET_FILENAME,
            text="---\n" + "\n".join(frontmatter) + f"\n---\n\n{normalized_body}\n",
        )
        logger.info(f"agent_preset create: {name}")

        return AgentPreset(
            name=preset_dir.name,
            description=normalized_description,
            path=preset_dir,
            model=normalized_model,
            body=normalized_body,
            base=base,
        )

    def remove(self, *, name: str) -> bool:
        """Delete a named preset directory and report whether it existed"""
        preset = self.load(name=name)

        if preset is None:
            logger.warning(f"agent_preset remove: not found {name}")

            return False

        if preset.path is None or preset.path.resolve().parent != self._directory.resolve():
            return False
        shutil.rmtree(path=preset.path)
        logger.info(f"agent_preset remove: {name}")

        return True

    def _load_info(self, preset_dir: Path) -> AgentPreset | None:
        """Parse one preset directory when its Markdown file exists"""
        preset_file = preset_dir / PRESET_FILENAME

        if not preset_file.exists():
            return None

        metadata, body = parse_frontmatter(text=preset_file.read_text(encoding="utf-8"))
        description = metadata.get("description", "")
        normalized_body = body.strip()

        if not description:
            description = normalized_body.split("\n\n")[0][:200]

        model = metadata.get("model", "").strip()

        if not model:
            model = None

        return AgentPreset(
            name=metadata.get("name", preset_dir.name),
            description=description,
            path=preset_dir,
            model=model,
            body=normalized_body,
            base=metadata.get("base", "implement").strip().lower(),
        )
