import os
import shutil
import warnings
from collections.abc import Callable
from pathlib import Path

from necli.infrastructure.persistence.settings_store import resolve_base_dir


def _resolve_base_dir() -> Path:
    """Share checkout, installed, and overridden data-root resolution with the settings store"""
    return resolve_base_dir()


def resource_path(*parts: str) -> Path:
    """Resolve a resource path, mapping the logical bundle key to bundled package data"""
    root = Path(__file__).resolve().parents[3]

    if parts and parts[0] == "_bundle":
        return root.joinpath("necli", "resources", "bundle", *parts[1:])

    return root.joinpath(*parts)


BASE_DIR = _resolve_base_dir()
SESSIONS_DIR = BASE_DIR / "sessions"
USER_SKILLS_DIR = BASE_DIR / "skills"
SUBAGENTS_DIR = BASE_DIR / "subagents"
CONFIG_FILE = BASE_DIR / "config.json"
APIS_FILE = BASE_DIR / "apis.json"
CHATGPT_AUTH_FILE = BASE_DIR / "chatgpt_auth.json"
UI_FILE = BASE_DIR / "ui.toml"
HOOKS_FILE = BASE_DIR / "hooks.json"
USER_PROMPT_FILE = BASE_DIR / "user_prompt.md"
USER_PROMPTS_DIR = BASE_DIR / "prompts"


def is_protected_path(path: str | Path) -> bool:
    """Recognize protected system and secret paths across Windows and POSIX forms"""
    raw = os.fspath(path)
    windows = os.name == "nt" or (len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in "\\/") or raw.startswith("\\\\")

    if windows:
        normalized = raw.replace("\\", "/").rstrip("/").casefold()
    else:
        normalized = os.path.abspath(raw).rstrip("/")

    protected_roots = (
        "/etc", "/usr", "/bin", "/sbin", "/boot", "/lib", "/var/lib",
        "/System", "/Library", "/Windows",
    )

    if windows:
        protected_roots = tuple(root.casefold() for root in protected_roots)

    if any(normalized == root or normalized.startswith(root + "/") for root in protected_roots):
        return True

    segments = normalized.split("/")

    if len(segments) > 1 and segments[0].endswith(":") and segments[1] == "windows":
        return True

    if ".ssh" in segments:
        return True

    return segments[-1] == ".env" or segments[-1].startswith(".env.")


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


def _migrate_user_skills(*, on_warning: Callable[[str], None] | None) -> None:
    """Move legacy user skills into the catalog without overwriting existing entries"""
    legacy = USER_SKILLS_DIR / "user"

    if legacy.is_symlink() or not legacy.is_dir() or (legacy / "SKILL.md").is_file():
        return

    conflicts = []

    for entry in sorted(legacy.iterdir()):
        target = USER_SKILLS_DIR / entry.name

        if target.exists() or target.is_symlink():
            conflicts.append(entry.name)
        else:
            entry.rename(target)

    if conflicts:
        message = f"Skills left in {legacy} because their destinations already exist: {', '.join(conflicts)}"

        if on_warning is None:
            warnings.warn(message=message, category=RuntimeWarning, stacklevel=2)
        else:
            on_warning(message)
    else:
        legacy.rmdir()


def ensure_dirs(*, on_warning: Callable[[str], None] | None = None) -> None:
    """Create runtime directories, migrate user skills, and seed bundled agents"""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    _seed_bundled(rel="agents", on_warning=on_warning)
    USER_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    _migrate_user_skills(on_warning=on_warning)
    SUBAGENTS_DIR.mkdir(parents=True, exist_ok=True)
