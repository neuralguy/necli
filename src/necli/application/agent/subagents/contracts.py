"""Final-answer contracts and bounded continuation for auxiliary model sessions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Sequence

ROLE_HEADINGS: dict[str, tuple[str, ...]] = {
    "scout": ("FINDINGS",),
    "implement": ("IMPLEMENTATION", "CHANGED", "VERIFICATION"),
    "verify": ("CHECKED", "GOAL", "OUTSTANDING"),
    "merge": (),
}
_HEADING = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*([A-Z][A-Z0-9_ ]*):?\*\*|([A-Z][A-Z0-9_ ]*))\s*:?\s*$")
_GOAL_ID = re.compile(r"^\s*(?:[-*]\s*)?\[(\d+\.\d+)\](?:\s|$)")


def parse_scout_reference(*, line: str) -> tuple[str, int, int] | None:
    """Parse an exact source path and inclusive one-based range from a CODE entry"""
    filename, separator, location = line.rpartition(" - ")
    start, colon, end = location.partition(":")

    if not separator or not filename or not colon or not start.isdecimal() or not end.isdecimal():
        return None

    first = int(start)
    last = int(end)

    if first < 1 or last < first:
        return None

    return filename, first, last


def _sections(answer: str, headings: Sequence[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    known = set(headings)
    for line in answer.splitlines():
        match = _HEADING.fullmatch(line)
        heading = (match.group(1) or match.group(2)).strip() if match else None
        if heading in known:
            current = heading
            sections.setdefault(heading, [])
        elif current is not None:
            sections[current].append(line)
    return sections


def required_headings(*, role: str, code: bool) -> tuple[str, ...]:
    """Select the final-answer headings for the worker's role and source mode"""
    if role == "scout" and code:
        return ("FINDINGS", "CODE", "IMPORTS")

    return ROLE_HEADINGS[role]


def validate_final_answer(
    answer: str, *, role: str,
    goal_ids: Sequence[str] | None = None,
    code: bool = False,
) -> tuple[str, ...]:
    """Validate structural headings and, when supplied, exact GOAL criterion coverage.

    Intentionally does not judge semantic correctness: a heading-only contract
    cannot prove that a verifier actually ran a command or found every defect.
    """
    required = required_headings(role=role, code=code)

    if not required:
        return ()

    sections = _sections(answer, required)
    issues = [f"missing heading {header}" for header in required if header not in sections]

    if role == "scout" and "CODE" in sections:
        for line in sections["CODE"]:
            if line.strip() and parse_scout_reference(line=line) is None:
                issues.append(f"CODE requires path - N:M without prose: {line}")

    if goal_ids is not None and role == "verify" and "GOAL" in sections:
        observed = [_GOAL_ID.match(line) for line in sections["GOAL"]]
        actual = [match.group(1) for match in observed if match]
        expected = list(goal_ids)
        if len(actual) != len(expected) or sorted(actual) != sorted(expected):
            missing = [item for item in expected if item not in actual]
            duplicate_or_extra = [item for item in actual if item not in expected or actual.count(item) > 1]
            details = []
            if missing:
                details.append("missing " + ", ".join(f"[{item}]" for item in missing))
            if duplicate_or_extra:
                details.append("unexpected/duplicate " + ", ".join(f"[{item}]" for item in duplicate_or_extra))
            if not details:
                details.append("criterion count mismatch")
            issues.append("GOAL criteria: " + "; ".join(details))
    return tuple(issues)


@dataclass(slots=True)
class FinalAnswerGuard:
    """Require a correctly formatted final answer, nudging at most three times."""
    role: str
    goal_ids: Sequence[str] | None = None
    code: bool = False
    max_nudges: int = 3
    nudges: int = 0
    pending_message: str | None = None
    failed_reason: str | None = None

    def should_continue(self, *, text: str, called_tools: bool) -> bool:
        """Continue after a tool batch or a recoverable malformed final turn."""
        self.pending_message = None
        if called_tools:
            self.nudges = 0
            return True
        issues = validate_final_answer(answer=text, role=self.role, goal_ids=self.goal_ids, code=self.code)
        if not issues:
            return False
        if self.nudges >= self.max_nudges:
            self.failed_reason = "invalid_final_answer: " + "; ".join(issues)
            return False
        self.nudges += 1
        required = required_headings(role=self.role, code=self.code)

        self.pending_message = (
            "Continue the task with the appropriate tool call, or return your final answer "
            "in the required format. Required standalone headings: " + ", ".join(required)
            + ". Format errors: " + "; ".join(issues)
            + f". Correction {self.nudges}/{self.max_nudges}."
        )
        return True
