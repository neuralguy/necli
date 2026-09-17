"""Manage skill discovery, persistence, activation state, and pending model instructions

Constants:
    SKILL_FILENAME - Names the markdown file read and written for every skill

Objects:
    logger - Records skill lifecycle events
    SkillInfo - Stores parsed metadata, instructions, and location for one skill
    _active_skills - Tracks the canonical names of skills active in the current process
    _pending_messages - Queues activation state changes for the next model message
    _state_lock - Protects active skill state and pending messages across threads

Functions:
    is_skill_active - Reports whether a named skill is active
    is_user_skill - Reports whether a skill belongs to the user skill directory
    consume_pending_messages - Removes and returns all queued skill state messages
    reset_active_skills - Clears active skills and queued messages for a new chat
    deactivate_skill - Deactivates a skill and queues the state change
    _load_skill_info - Parses one known skill directory into skill metadata
    discover_skills - Returns bundled and user skills with user definitions taking precedence
    load_skill - Finds a discovered skill by its canonical name
    create_skill - Writes and returns a new user skill
    remove_skill - Deletes a user skill and clears its active state
    activate_skill - Activates a discovered skill and queues its instructions
"""

from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from config import paths
from config.atomic import atomic_write_text
from config.frontmatter import parse_frontmatter
from config.logger import logger
from config.paths import safe_child_path
from prompts.skills import format_skill_activation, format_skill_deactivation

SKILL_FILENAME = "SKILL.md"

_active_skills: set[str] = set()
_pending_messages: list[str] = []
_state_lock = threading.RLock()


@dataclass
class SkillInfo:
    """Store parsed metadata, instructions, and location for one skill"""

    name: str
    description: str
    path: Path
    body: str


def is_skill_active(name: str) -> bool:
    """Report whether a named skill is active"""
    with _state_lock:
        return name in _active_skills


def is_user_skill(skill: SkillInfo) -> bool:
    """Report whether a skill belongs to the user skill directory"""
    return skill.path.parent.resolve() == paths.USER_SKILLS_DIR.expanduser().resolve()


def consume_pending_messages() -> list[str]:
    """Remove and return all queued skill state messages"""
    with _state_lock:
        messages = list(_pending_messages)
        _pending_messages.clear()
        return messages


def reset_active_skills() -> None:
    """Clear active skills and queued messages for a new chat"""
    with _state_lock:
        _active_skills.clear()
        _pending_messages.clear()


def deactivate_skill(name: str) -> None:
    """Deactivate a skill and queue the state change"""
    logger.info(f"skill deactivate: {name}")
    message = format_skill_deactivation(name=name)
    with _state_lock:
        _active_skills.discard(name)
        _pending_messages.append(message)


def _load_skill_info(skill_dir: Path) -> SkillInfo:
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


def discover_skills() -> list[SkillInfo]:
    """Return bundled and user skills with user definitions taking precedence"""
    skills_by_name: dict[str, SkillInfo] = {}
    skill_directories = (
        paths.resource_path("_bundle", "skills", "default"),
        paths.USER_SKILLS_DIR,
    )
    for base_directory in skill_directories:
        if not base_directory.exists():
            continue

        for skill_directory in sorted(base_directory.iterdir()):
            if not (skill_directory / SKILL_FILENAME).is_file():
                continue

            skill = _load_skill_info(skill_dir=skill_directory)
            skills_by_name[skill.name] = skill

    return sorted(skills_by_name.values(), key=lambda skill: skill.name)


def load_skill(name: str) -> SkillInfo | None:
    """Find a discovered skill by its canonical name"""
    stripped = name.strip()
    for skill in discover_skills():
        if skill.name == stripped:
            return skill

    return None


def create_skill(name: str, description: str, content: str) -> SkillInfo:
    """Write and return a new user skill"""
    paths.USER_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    skill_directory = safe_child_path(base=paths.USER_SKILLS_DIR, name=name)
    if skill_directory is None:
        raise ValueError(f"Invalid skill name: {name!r}")

    skill_directory.mkdir(parents=True, exist_ok=True)
    safe_description = " ".join(description.splitlines()).strip()
    skill_text = (
        f"---\nname: {skill_directory.name}\ndescription: {safe_description}\n---\n\n"
        f"{content.rstrip()}\n"
    )
    atomic_write_text(
        path=skill_directory / SKILL_FILENAME,
        text=skill_text,
    )
    return _load_skill_info(skill_dir=skill_directory)


def remove_skill(name: str) -> bool:
    """Delete a user skill and clear its active state"""
    skill = load_skill(name=name)
    if skill is None or not is_user_skill(skill=skill):
        logger.warning(f"skill remove: user skill not found {name}")
        return False

    shutil.rmtree(path=skill.path)
    with _state_lock:
        _active_skills.discard(skill.name)

    logger.info(f"skill remove: {name}")
    return True


def activate_skill(name: str) -> None:
    """Activate a discovered skill and queue its instructions"""
    skill = load_skill(name=name)
    if skill is None:
        logger.warning(f"skill activate: not found {name}")
        return

    logger.info(f"skill activate: {skill.name}")
    message = format_skill_activation(name=skill.name, body=skill.body)
    with _state_lock:
        _active_skills.add(skill.name)
        _pending_messages.append(message)
