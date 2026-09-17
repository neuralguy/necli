"""Resolve runtime data and bundled-resource paths

Constants:
    BASE_DIR: Locates the runtime data root
    SESSIONS_DIR: Locates persisted sessions
    SKILLS_DIR: Locates skill data
    USER_SKILLS_DIR: Locates user-created skills
    CONFIG_FILE: Locates general settings
    APIS_FILE: Locates provider settings
    CHATGPT_AUTH_FILE: Locates OAuth credentials
    UI_FILE: Locates UI customization settings
    HOOKS_FILE: Locates hook settings
    USER_PROMPT_FILE: Locates legacy custom role instructions during migration
    USER_PROMPTS_DIR: Locates saved custom role prompts
    MEMORY_DIR: Locates persistent memory

Functions:
    _resolve_base_dir: Resolves the runtime data root for source, frozen, and overridden installations
    resource_path: Resolves a packaged read-only resource
    safe_child_path: Resolves a direct child while rejecting traversal and symlink escapes
    memory_dir_for: Resolves project-specific persistent memory
    global_memory_dir: Resolves global persistent memory
    _seed_bundled: Seeds one bundled user-editable resource directory
    ensure_dirs: Creates required runtime directories and seeds bundled agents
"""

import hashlib
import os
import shutil
import sys
from importlib import resources
from pathlib import Path

from config.logger import logger


def _resolve_base_dir() -> Path:
    """Resolve the runtime data root for source, frozen, and overridden installations"""
    env = os.environ.get("NECLI_HOME")

    if env:
        return Path(env).expanduser().resolve()

    if getattr(sys, "frozen", False):
        return Path.home() / ".necli"

    # The source layout places the runtime data directory above the package root
    return Path(__file__).resolve().parent.parent.parent / ".data"


def resource_path(*parts: str) -> Path:
    """Resolve a packaged read-only resource across frozen, source, and wheel layouts"""
    frozen_base = getattr(sys, "_MEIPASS", None)

    if frozen_base:
        candidate = Path(frozen_base).joinpath(*parts)
        if candidate.exists():
            return candidate
    src_base = Path(__file__).resolve().parent.parent
    candidate = src_base.joinpath(*parts)

    if candidate.exists():
        return candidate

    try:
        bundled = resources.files("_bundle").joinpath(*parts)
        if bundled.is_file() or bundled.is_dir():
            return Path(str(bundled))
    except (ModuleNotFoundError, NotADirectoryError, FileNotFoundError, TypeError):
        # Older Python namespace-package paths can reject multi-part joins
        pass
    return candidate


BASE_DIR = _resolve_base_dir()
SESSIONS_DIR = BASE_DIR / "sessions"
SKILLS_DIR = BASE_DIR / "skills"
USER_SKILLS_DIR = SKILLS_DIR / "user"
CONFIG_FILE = BASE_DIR / "config.json"
APIS_FILE = BASE_DIR / "apis.json"
CHATGPT_AUTH_FILE = BASE_DIR / "chatgpt_auth.json"
UI_FILE = BASE_DIR / "ui.json"
HOOKS_FILE = BASE_DIR / "hooks.json"
USER_PROMPT_FILE = BASE_DIR / "user_prompt.md"
USER_PROMPTS_DIR = BASE_DIR / "prompts"
MEMORY_DIR = BASE_DIR / "memory"


def safe_child_path(base: Path, name: str) -> Path | None:
    """Return a direct child while rejecting traversal and escaping symlinks"""
    raw = name.strip()
    if (
        not raw
        or raw in {".", ".."}
        or "\x00" in raw
        or "/" in raw
        or "\\" in raw
        or "\n" in raw
        or "\r" in raw
    ):
        return None
    try:
        base_resolved = base.expanduser().resolve()
        candidate = (base / raw).expanduser().resolve()
        candidate.relative_to(base_resolved)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate


def memory_dir_for(working_dir: str | None = None) -> Path:
    """Resolve a project-specific persistent-memory directory"""
    if working_dir is None:
        base = Path.cwd()
    else:
        base = Path(working_dir).expanduser().resolve()

    # A readable prefix plus a digest avoids collisions between equal directory names
    slug = base.name or "root"
    digest = hashlib.sha1(str(base).encode("utf-8")).hexdigest()[:10]
    return MEMORY_DIR / f"{slug}-{digest}"


def global_memory_dir() -> Path:
    """Resolve the cross-project persistent-memory directory"""
    return MEMORY_DIR / "_global"


def _seed_bundled(rel: str) -> None:
    """Seed one bundled user-editable resource directory on first use"""
    src = resource_path("_bundle", *rel.split("/"))
    dst = BASE_DIR / rel

    if not src.exists() or dst.exists():
        return

    try:
        shutil.copytree(src=src, dst=dst)
    except OSError as exc:
        logger.warning(f"Failed to seed bundled resource {src} to {dst}: {exc}")


def ensure_dirs() -> None:
    """Create required runtime directories and seed bundled agents"""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    _seed_bundled(rel="agents")
    USER_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
