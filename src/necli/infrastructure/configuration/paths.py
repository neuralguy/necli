import hashlib
import os
import shutil
import sys
from pathlib import Path
from collections.abc import Callable
import warnings

from necli.infrastructure.persistence.settings_store import resolve_base_dir


def _resolve_base_dir() -> Path:
    """Share source/frozen/overridden data-root resolution with the settings store."""
    return resolve_base_dir()

def resource_path(*parts: str) -> Path:
    """Return the filesystem path of a bundled resource in source, wheel or frozen mode.

    ``_bundle`` is the stable *logical* resource key, not a top-level Python
    package. All editable defaults are stored under ``necli.resources.bundle``.
    """
    roots = []
    frozen_base = getattr(sys, "_MEIPASS", None)
    if frozen_base:
        roots.append(Path(frozen_base))
    roots.append(Path(__file__).resolve().parents[3])

    if parts and parts[0] == "_bundle":
        for root in roots:
            candidate = root.joinpath("necli", "resources", "bundle", *parts[1:])
            if candidate.exists():
                return candidate
        # Compatibility for existing frozen builds only; no legacy Python module.
        if frozen_base:
            legacy = Path(frozen_base).joinpath(*parts)
            if legacy.exists():
                return legacy
        return roots[-1].joinpath("necli", "resources", "bundle", *parts[1:])

    for root in roots:
        candidate = root.joinpath(*parts)
        if candidate.exists():
            return candidate
    return roots[-1].joinpath(*parts)


BASE_DIR = _resolve_base_dir()
SESSIONS_DIR = BASE_DIR / "sessions"
SKILLS_DIR = BASE_DIR / "skills"
USER_SKILLS_DIR = SKILLS_DIR / "user"
SUBAGENTS_DIR = BASE_DIR / "subagents"
CONFIG_FILE = BASE_DIR / "config.json"
APIS_FILE = BASE_DIR / "apis.json"
CHATGPT_AUTH_FILE = BASE_DIR / "chatgpt_auth.json"
UI_FILE = BASE_DIR / "ui.toml"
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


def subagents_run_dir(run_id: str) -> Path:
    """Resolve the scratch directory for one subagent run"""
    return SUBAGENTS_DIR / run_id


def _seed_bundled(rel: str, *, on_warning: Callable[[str], None] | None = None) -> None:
    """Seed one bundled user-editable resource directory on first use"""
    src = resource_path("_bundle", *rel.split("/"))
    dst = BASE_DIR / rel

    if not src.exists() or dst.exists():
        return

    try:
        shutil.copytree(src=src, dst=dst)
    except OSError as exc:
        message = f"Failed to seed bundled resource {src} to {dst}: {exc}"
        if on_warning is None:
            warnings.warn(message, RuntimeWarning, stacklevel=2)
        else:
            on_warning(message)


def ensure_dirs(*, on_warning: Callable[[str], None] | None = None) -> None:
    """Create required runtime directories and seed bundled agents"""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    _seed_bundled(rel="agents", on_warning=on_warning)
    USER_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    SUBAGENTS_DIR.mkdir(parents=True, exist_ok=True)
