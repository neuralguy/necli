import json
import shutil
from collections.abc import Sequence
from pathlib import Path

from necli.core.models.workspace import AgentPreset
from necli.core.ports.workspace import AgentPresetRepository
from necli.infrastructure.configuration.frontmatter import parse_frontmatter
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import BASE_DIR, resource_path, safe_child_path
from necli.infrastructure.persistence.atomic import atomic_write_text


class FilesystemAgentPresetRepository(AgentPresetRepository):
    """Own immutable system roles, execution settings, and user role files"""

    def __init__(self, *, directory: Path | None = None) -> None:
        """Store the preset directory"""
        if directory is None:
            self._directory = BASE_DIR / "agents"
        else:
            self._directory = directory

    @property
    def directory(self) -> Path:
        """Return the repository-owned preset directory"""
        return self._directory

    def _load_info(self, *, preset_dir: Path) -> AgentPreset | None:
        """Load bundled instructions or a user-authored role document"""
        name = preset_dir.name
        metadata = {}
        body = ""
        preset_file = preset_dir / "AGENT.md"

        if preset_file.is_file():
            metadata, body = parse_frontmatter(text=preset_file.read_text(encoding="utf-8"))

        system = name in {"scout", "implement", "verify", "merge"}

        if system:
            body = resource_path("_bundle", "agents", name, "AGENT.md").read_text(encoding="utf-8")
            base = name
            description = name
            settings_file = preset_dir / "settings.json"

            if settings_file.is_file():
                settings = json.loads(s=settings_file.read_text(encoding="utf-8"))
                tools = None

                if settings["tools"] is not None:
                    tools = tuple(settings["tools"])

                check_rounds = settings.get("check_rounds", 2)

                if type(check_rounds) is not int or check_rounds < 1:
                    raise ValueError("check_rounds must be a positive integer")

                return AgentPreset(name=name, description=description, base=base, body=body.strip(), path=preset_dir,
                                   model=settings["model"], provider=settings.get("provider") or None, effort=settings["effort"], tools=tools, system=True, check_rounds=check_rounds)
        else:
            if not preset_file.is_file():
                return None

            name = metadata.get("name", name)
            base = metadata.get("base", "implement")
            description = metadata.get("description", body.strip().split("\n\n")[0][:200])

            if base not in {"scout", "implement", "verify"} or name in {"scout", "implement", "verify", "merge"}:
                raise ValueError(f"Invalid user role: {name!r}, base {base!r}")

        tools = None

        if "tools" in metadata:
            tools = tuple(part.strip() for part in metadata["tools"].split(",") if part.strip())

        return AgentPreset(name=name, description=description, body=body.strip(), model=metadata.get("model") or None,
                           path=preset_dir, base=base, effort=metadata.get("effort", "default"), tools=tools, system=system, provider=metadata.get("provider") or None)

    def list(self) -> Sequence[AgentPreset]:
        """List system roles first and user roles ordered by directory name"""
        presets = [self._load_info(preset_dir=self._directory / name) for name in ("scout", "implement", "verify", "merge")]

        if self._directory.is_dir():
            for preset_dir in sorted(self._directory.iterdir()):
                if not preset_dir.is_dir() or preset_dir.name in {"scout", "implement", "verify", "merge"}:
                    continue

                preset = self._load_info(preset_dir=preset_dir)

                if preset is not None:
                    if any(current.name == preset.name for current in presets):
                        raise ValueError(f"Duplicate user role: {preset.name}")

                    presets.append(preset)

        return presets

    def load(self, name: str) -> AgentPreset | None:
        """Find a role by its declared name"""
        for preset in self.list():
            if preset.name == name.strip():
                return preset

        return None

    def create(self, *, name: str, description: str, body: str, model: str | None = None, provider: str | None = None, base: str = "implement", effort: str = "default", tools: tuple[str, ...] | None = None) -> AgentPreset:
        """Write a user role without modifying system instructions"""
        preset_dir = safe_child_path(base=self._directory, name=name)

        if preset_dir is None:
            raise ValueError(f"Invalid agent preset name: {name!r}")

        if preset_dir.name in {"scout", "implement", "verify", "merge"}:
            raise ValueError(f"System role is read-only: {name}")

        if base not in {"scout", "implement", "verify"}:
            raise ValueError(f"Unknown base role: {base}")

        preset_dir.mkdir(parents=True, exist_ok=True)
        normalized_description = " ".join(description.splitlines()).strip()
        normalized_model = None

        if model:
            normalized_model = " ".join(model.splitlines()).strip() or None

        frontmatter = [f"name: {preset_dir.name}", f"description: {normalized_description}", f"base: {base}", f"effort: {effort}"]

        if normalized_model:
            frontmatter.append(f"model: {normalized_model}")

        if provider and normalized_model:
            provider = " ".join(provider.splitlines()).strip()
        else:
            provider = None

        if provider:
            frontmatter.append(f"provider: {provider}")

        if tools is not None:
            frontmatter.append(f"tools: {', '.join(tools)}")

        normalized_body = body.strip()
        atomic_write_text(path=preset_dir / "AGENT.md", text="---\n" + "\n".join(frontmatter) + f"\n---\n\n{normalized_body}\n")
        logger.info(f"agent_preset create: {name}")
        return AgentPreset(name=preset_dir.name, description=normalized_description, path=preset_dir, model=normalized_model,
                           body=normalized_body, base=base, effort=effort, tools=tools, provider=provider)

    def configure(self, *, name: str, model: str | None, effort: str, tools: tuple[str, ...] | None, check_rounds: int | None = None, provider: str | None = None) -> AgentPreset:
        """Save execution settings separately from immutable system prompts"""
        preset = self.load(name=name)

        if preset is None:
            raise ValueError(f"Unknown role: {name}")

        if provider is None and model and model == preset.model:
            provider = preset.provider

        if not model:
            provider = None

        if check_rounds is not None:
            if not preset.system or preset.name != "verify":
                raise ValueError("check_rounds is only configurable for the verify system role")

            if type(check_rounds) is not int or check_rounds < 1:
                raise ValueError("check_rounds must be a positive integer")
        else:
            check_rounds = preset.check_rounds

        if preset.system:
            settings_file = preset.path / "settings.json"
            settings_file.parent.mkdir(parents=True, exist_ok=True)
            settings = {"model": model, "provider": provider, "effort": effort, "tools": tools}

            if preset.name == "verify":
                settings["check_rounds"] = check_rounds

            atomic_write_text(path=settings_file, text=json.dumps(obj=settings, ensure_ascii=False, indent=2) + "\n")
            return self.load(name=name)

        return self.create(name=preset.path.name, description=preset.description, body=preset.body, model=model, provider=provider,
                           base=preset.base, effort=effort, tools=tools)

    def remove(self, *, name: str) -> bool:
        """Delete a user role while keeping every system role immutable"""
        preset = self.load(name=name)

        if preset is None:
            return False

        if preset.system:
            raise ValueError(f"System role is read-only: {name}")

        if preset.path.resolve().parent != self._directory.resolve():
            raise ValueError(f"Role is outside the preset directory: {name}")

        shutil.rmtree(path=preset.path)
        logger.info(f"agent_preset remove: {name}")
        return True
