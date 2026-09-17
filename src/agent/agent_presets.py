"""Manage reusable subagent presets stored in Markdown files.

Constants:
    AGENTS_DIR - Locates the directory containing user-created presets
    PRESET_FILENAME - Names the Markdown file stored in each preset directory

Classes:
    AgentPreset - Represents a discovered preset
        body - Returns the instructions loaded from the preset file

Functions:
    get_agents_dir - Returns the directory displayed by the interactive preset menu
    _load_preset_info - Parses one preset directory into an AgentPreset when its file exists
    list_presets - Returns all readable preset directories ordered by name
    load_preset - Finds a preset by its declared name or safe directory name
    create_preset - Writes a normalized preset file and returns its metadata
    remove_preset - Deletes a named preset directory and reports whether it existed
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from config.atomic import atomic_write_text
from config.frontmatter import parse_frontmatter
from config.logger import logger
from config.paths import BASE_DIR, safe_child_path

AGENTS_DIR = BASE_DIR / "agents"
PRESET_FILENAME = "AGENT.md"


@dataclass
class AgentPreset:
    """Represent a reusable subagent preset"""

    name: str
    description: str
    path: Path
    model: str | None = None
    body: str = ""


def get_agents_dir() -> Path:
    """Return the directory displayed by the interactive preset menu"""

    return AGENTS_DIR


def _load_preset_info(preset_dir: Path) -> AgentPreset | None:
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
    )


def list_presets() -> list[AgentPreset]:
    """Return all readable preset directories ordered by name"""

    if not AGENTS_DIR.exists():
        return []

    presets = []

    for preset_dir in sorted(AGENTS_DIR.iterdir()):
        if preset_dir.is_dir():
            preset = _load_preset_info(preset_dir=preset_dir)

            if preset is not None:
                presets.append(preset)

    return presets


def load_preset(name: str) -> AgentPreset | None:
    """Find a preset by its declared name or safe directory name"""

    if not name:
        return None

    normalized_name = name.strip()

    for preset in list_presets():
        if preset.name == normalized_name:
            return preset

    preset_dir = safe_child_path(AGENTS_DIR, normalized_name)

    if preset_dir is not None and preset_dir.is_dir():
        return _load_preset_info(preset_dir=preset_dir)

    return None


def create_preset(
    name: str,
    description: str,
    body: str,
    model: str | None = None,
) -> AgentPreset:
    """Write a normalized preset file and return its metadata"""

    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    preset_dir = safe_child_path(AGENTS_DIR, name)

    if preset_dir is None:
        raise ValueError(f"Invalid agent preset name: {name!r}")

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
    )


def remove_preset(name: str) -> bool:
    """Delete a named preset directory and report whether it existed"""

    preset = load_preset(name=name)

    if preset is None:
        logger.warning(f"agent_preset remove: not found {name}")
        return False

    shutil.rmtree(path=preset.path)
    logger.info(f"agent_preset remove: {name}")

    return True
