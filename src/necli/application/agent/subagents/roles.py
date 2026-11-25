"""Single authoritative built-in subagent capability matrix."""
from __future__ import annotations

ROLE_TOOLS: dict[str, frozenset[str]] = {
    "scout": frozenset({"grep", "read", "web_search"}),
    "implement": frozenset({"grep", "read", "shell", "patch_file", "create_file", "expand_tool_result"}),
    "verify": frozenset({"grep", "read", "shell", "expand_tool_result"}),
    "mentor": frozenset({"grep", "read", "shell", "expand_tool_result"}),
    "merge": frozenset({"grep", "read", "patch_file", "shell"}),
}


def role_has_tool(*, role: str, name: str) -> bool:
    """Decide tool exposure and execution by one matching rule."""
    return name in ROLE_TOOLS.get(role, ())


def verification_check_tool(name: str) -> bool:
    """Identify read or execution tools that can provide independent review evidence."""
    return name in {"grep", "read", "shell"}
