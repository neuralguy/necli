"""Parse and resolve reusable subagent role contracts."""
from __future__ import annotations

import re
from collections.abc import Sequence

from necli.core.models.workspace import AgentPreset
from necli.application.agent.subagents.contracts import ROLE_HEADINGS

BUILTIN_ROLES = frozenset({"scout", "implement", "verify", "merge"})
CUSTOM_BASES = frozenset({"scout", "implement", "verify"})
_HEADING = re.compile(r"^(?:[-*]\s+)?(?:#{1,6}\s+)?(?:\*\*)?([A-Z][A-Z0-9_ ]*)(?:\*\*)?\s*:?\s*$")
_SECTION = re.compile(r"^#{2}\s+(.+?)\s*$", flags=re.IGNORECASE)


def output_headings(body: str) -> tuple[str, ...] | None:
    """Extract the uppercase heading list from an optional ## Output format section.

    A declared but invalid section is an error, never a silent fallback to a
    weaker output contract.
    """
    inside = False
    found = False
    headings: list[str] = []
    for line in body.splitlines():
        section = _SECTION.fullmatch(line.strip())
        if section:
            if inside:
                break
            if section.group(1).strip().lower() == "output format":
                found = inside = True
            continue
        if not inside or not line.strip():
            continue
        match = _HEADING.fullmatch(line.strip())
        if not match:
            raise ValueError("## Output format must contain only uppercase headings")
        name = match.group(1).strip()
        if name in headings:
            raise ValueError(f"duplicate output heading: {name}")
        headings.append(name)
    if not found:
        return None
    if not headings:
        raise ValueError("## Output format must contain at least one heading")
    return tuple(headings)


def validate_preset(preset: AgentPreset) -> AgentPreset:
    if preset.name in BUILTIN_ROLES:
        raise ValueError(f"reserved agent role name: {preset.name}")
    if preset.base not in CUSTOM_BASES:
        raise ValueError(f"preset {preset.name}: invalid base {preset.base!r}; choose scout, implement, or verify")
    headings = output_headings(preset.body)
    if headings is not None and preset.base == "verify":
        missing = set(ROLE_HEADINGS["verify"]) - set(headings)
        if missing:
            raise ValueError(
                f"preset {preset.name}: verify output format must include "
                + ", ".join(sorted(missing))
            )
    return preset


def selectable_presets(presets: Sequence[AgentPreset]) -> dict[str, AgentPreset]:
    """Filter reserved names; validate chosen custom roles before scheduling."""
    return {preset.name: preset for preset in presets if preset.name not in BUILTIN_ROLES}
