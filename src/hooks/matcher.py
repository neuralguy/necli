"""Match configured hooks against a tool call

Constants:
    _RULE_RE: Matches a tool name with an optional parenthesized glob argument

Functions:
    matcher_matches: Checks whether a matcher group includes a tool name
    _arg_haystack: Collects string tool arguments that can match a rule pattern
    if_matches: Checks whether an optional permission-style rule matches a tool call
"""

from __future__ import annotations

import fnmatch
import re
from typing import Any

# Match a tool identifier beginning with a letter, underscore, or asterisk and an optional parenthesized argument without closing parentheses
_RULE_RE = re.compile(r"^\s*([A-Za-z_*][\w*]*)\s*(?:\(([^)]*)\))?\s*$")


def matcher_matches(matcher: str, tool_name: str) -> bool:
    """Check whether a matcher group includes a tool name"""
    normalized_matcher = matcher.strip()

    if normalized_matcher in ("", "*"):
        return True

    if "|" in normalized_matcher:
        return any(
            matcher_matches(matcher=part, tool_name=tool_name)
            for part in normalized_matcher.split("|")
        )

    return fnmatch.fnmatch(name=tool_name, pat=normalized_matcher)


def _arg_haystack(tool_input: dict[str, Any] | None) -> list[str]:
    """Collect string tool arguments that can match a rule pattern"""
    if tool_input is None:
        tool_input = {}

    candidates: list[str] = []
    command = tool_input.get("command")

    if isinstance(command, str) and command:
        candidates.append(command)

    for key in ("path", "file", "file_path", "target", "url", "query", "name"):
        value = tool_input.get(key)

        if isinstance(value, str) and value:
            candidates.append(value)

    paths = tool_input.get("paths")

    if isinstance(paths, (list, tuple)):
        candidates.extend(str(path) for path in paths if path)

    return candidates


def if_matches(rule: str | None, tool_name: str, tool_input: dict[str, Any] | None) -> bool:
    """Check whether an optional permission-style rule matches a tool call"""
    if rule is None or not rule.strip():
        return True

    parsed = _RULE_RE.match(rule.strip())

    if parsed is None:
        return False

    rule_tool = parsed.group(1)
    rule_arg = parsed.group(2)

    if rule_tool not in ("*", tool_name) and not fnmatch.fnmatch(name=tool_name, pat=rule_tool):
        return False

    if rule_arg is None or rule_arg.strip() in ("", "*"):
        return True

    pattern = rule_arg.strip()

    for haystack in _arg_haystack(tool_input=tool_input):
        if fnmatch.fnmatch(name=haystack, pat=pattern) or pattern in haystack:
            return True

    return False
