"""Assemble mode-specific delegation instructions without exposing preset bodies."""
from __future__ import annotations

from collections.abc import Iterable


def format_subagent_instructions(
    *, template: str, models: Iterable[str], roles: Iterable[tuple[str, str]],
    helper_model: str, main_model: str, custom_roles_supported: bool,
) -> str:
    """Append runtime capabilities to the current mode's static contract."""
    model_items = sorted(set(models))
    unique_roles = sorted(set(roles))
    model_lines = "\n".join(f"- `{item}`" for item in model_items) or "- No additional configured models"
    role_lines = "\n".join(f"- `{name}`: {description}" for name, description in unique_roles)
    if not role_lines:
        role_lines = "- No custom roles configured"
    role_notice = "User roles can be selected via `role`." if custom_roles_supported else (
        "Custom roles are listed for discovery only; the current runtime cannot execute them yet. "
        "Use `scout`, `implement`, or `verify` until custom-role execution is implemented."
    )
    return (
        f"{template.strip()}\n\n"
        "## Available models (this session)\n\n"
        f"Main: `{main_model}`. Effective helper: `{helper_model}`.\n"
        "Use `model:\"main\"` for the current main model, or one of these resolvable model IDs:\n"
        f"{model_lines}\n\n"
        "## Custom roles (name and description only)\n\n"
        f"{role_lines}\n\n{role_notice}\n"
    )
