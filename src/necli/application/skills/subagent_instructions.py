from __future__ import annotations

from collections.abc import Iterable


def format_subagent_instructions(
    *, template: str, models: Iterable[str], helper_model: str, main_model: str,
) -> str:
    """Append available models to the current mode's delegation contract"""
    model_lines = "\n".join(f"- `{item}`" for item in sorted(set(models))) or "- No additional configured models"
    return (
        f"{template.strip()}\n\n"
        "## Available models (this session)\n\n"
        f"Main: `{main_model}`. Effective helper: `{helper_model}`\n"
        "Use `model:\"main\"` for the current main model, or one of these resolvable model IDs:\n"
        f"{model_lines}\n"
    )
