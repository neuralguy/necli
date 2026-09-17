"""Persist and select named user role prompts

Classes:
    UserPrompt - Represents one saved role prompt

Functions:
    _prompt_path - Resolves a validated prompt name inside the prompt directory
    _migrate_legacy_prompt - Moves the legacy single prompt into the named library
    list_user_prompts - Lists every saved user prompt
    get_active_user_prompt - Returns the selected prompt when it exists
    create_user_prompt - Creates and selects a named prompt
    select_user_prompt - Selects an existing prompt
    delete_user_prompt - Deletes a prompt and clears its selection
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from config.atomic import atomic_write_text
from config.paths import USER_PROMPT_FILE, USER_PROMPTS_DIR, safe_child_path
from config.settings import get, set_value


@dataclass(frozen=True)
class UserPrompt:
    """Represent one saved role prompt"""

    name: str
    path: Path
    text: str


def _prompt_path(name: str) -> Path:
    """Resolve a validated prompt name inside the prompt directory"""
    normalized = name.strip()
    path = safe_child_path(base=USER_PROMPTS_DIR, name=f"{normalized}.md")

    if path is None or normalized in {"", ".", ".."}:
        raise ValueError("Invalid prompt name")

    return path


def _migrate_legacy_prompt() -> None:
    """Move the legacy single prompt into the named library"""

    if not USER_PROMPT_FILE.exists():
        return

    text = USER_PROMPT_FILE.read_text(encoding="utf-8").strip()

    if text:
        name = "default"
        path = _prompt_path(name=name)
        suffix = 2

        while path.exists():
            name = f"default-{suffix}"
            path = _prompt_path(name=name)
            suffix += 1

        atomic_write_text(path=path, text=f"{text}\n")

        if not get(key="active_user_prompt", default=""):
            set_value(key="active_user_prompt", value=name)

    USER_PROMPT_FILE.unlink()
    return None


def list_user_prompts() -> list[UserPrompt]:
    """List every saved user prompt"""
    _migrate_legacy_prompt()

    if not USER_PROMPTS_DIR.exists():
        return []

    prompts = []

    for path in sorted(USER_PROMPTS_DIR.glob("*.md"), key=lambda item: item.name.casefold()):
        prompts.append(
            UserPrompt(
                name=path.stem,
                path=path,
                text=path.read_text(encoding="utf-8").strip(),
            )
        )

    return prompts


def get_active_user_prompt() -> UserPrompt | None:
    """Return the selected prompt when it exists"""
    name = get(key="active_user_prompt", default="")

    if not name:
        _migrate_legacy_prompt()
        name = get(key="active_user_prompt", default="")

    if not name:
        return None

    path = _prompt_path(name=name)

    if not path.exists():
        return None

    return UserPrompt(
        name=name,
        path=path,
        text=path.read_text(encoding="utf-8").strip(),
    )


def create_user_prompt(name: str, text: str = "") -> UserPrompt:
    """Create and select a named prompt"""
    path = _prompt_path(name=name)

    if path.exists():
        raise ValueError("Prompt already exists")

    normalized_text = text.strip()

    if normalized_text:
        normalized_text = f"{normalized_text}\n"

    atomic_write_text(path=path, text=normalized_text)
    prompt = UserPrompt(name=path.stem, path=path, text=normalized_text.strip())
    set_value(key="active_user_prompt", value=prompt.name)
    return prompt


def select_user_prompt(name: str) -> None:
    """Select an existing prompt"""
    path = _prompt_path(name=name)

    if not path.exists():
        raise FileNotFoundError(path)

    set_value(key="active_user_prompt", value=path.stem)
    return None


def delete_user_prompt(name: str) -> None:
    """Delete a prompt and clear its selection"""
    path = _prompt_path(name=name)
    path.unlink()

    if get(key="active_user_prompt", default="") == path.stem:
        set_value(key="active_user_prompt", value="")

    return None
