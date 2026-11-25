"""Strict, deterministic gate for publishing an independently reviewed integration."""
from __future__ import annotations

import re
from collections.abc import Sequence

from necli.application.agent.subagents.contracts import validate_final_answer

_HEADING = re.compile(r"^\s*(?:#{1,6}\s+)?\*\*?(CHECKED|GOAL|OUTSTANDING):?\*\*?\s*$|^\s*(?:#{1,6}\s+)?(CHECKED|GOAL|OUTSTANDING):?\s*$")
_GOAL = re.compile(r"^\s*(?:[-*]\s*)?\[(\d+\.\d+)\]\s+(.+?)\s+-\s+(PASS|FAIL|✅|❌)\s*$")


def assess_integration_review(*, response: str, criteria: Sequence[tuple[str, str]],
                              observed_checks: int) -> tuple[bool, str]:
    """Gate publication on an actual check and explicit, complete positive verdicts.

    A model's assertions remain untrusted; these checks only reject structurally
    insufficient reports, not prove semantic correctness of the code.
    """
    expected = {key: text for key, text in criteria}
    issues = list(validate_final_answer(answer=response, role="verify", goal_ids=tuple(expected)))
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in response.splitlines():
        match = _HEADING.fullmatch(line)
        if match:
            current = match.group(1) or match.group(2)
            sections[current] = []
        elif current is not None:
            sections[current].append(line.strip())
    if observed_checks <= 0:
        issues.append("no successful read/grep/shell check was observed by the runtime")
    checks = [line for line in sections.get("CHECKED", []) if line]
    if not checks or all(line.lower() in {"none", "not checked", "n/a"} for line in checks):
        issues.append("CHECKED does not report any performed check")
    goal_lines = [line for line in sections.get("GOAL", []) if line]
    for line in goal_lines:
        match = _GOAL.fullmatch(line)
        if match is None:
            issues.append(f"malformed GOAL entry: {line[:120]}")
            continue
        key, criterion, verdict = match.groups()
        if key in expected and criterion.strip() != expected[key].strip():
            issues.append(f"criterion [{key}] was changed in the report")
        if verdict in {"FAIL", "❌"}:
            issues.append(f"criterion [{key}] not accepted")
    outstanding = [line for line in sections.get("OUTSTANDING", []) if line]
    if outstanding != ["none"]:
        issues.append("OUTSTANDING is not exactly 'none'")
    return (not issues, "; ".join(dict.fromkeys(issues)) or "all integration criteria accepted")
