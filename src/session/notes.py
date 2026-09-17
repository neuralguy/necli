"""Persist and format generated continuity notes for saved sessions

Constants:
    _MAX_NOTE_CHARS: Limits generated notes while retaining stable and recent context

Functions:
    notes_path: Returns the continuity-notes path for a session directory
    _trim: Normalizes whitespace and limits text around its midpoint
    _extract_file_mentions: Extracts unique project file paths in encounter order
    _collect_errors: Collects recent message content that reports failures
    _task_spec: Combines the initial user request with the latest correction
    _truncate_notes: Retains the beginning and end of notes that exceed the size limit
    format_session_notes_block: Formats nonempty saved notes for model context
    save_session_notes: Generates and atomically saves notes from a session
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from config.atomic import atomic_write_text

if TYPE_CHECKING:
    from session.message import Message
    from session.session import Session

_MAX_NOTE_CHARS = 12000


def notes_path(session_dir: str | Path) -> Path:
    """Return the continuity-notes path for a session directory"""
    return Path(session_dir) / "session_notes.md"


def _trim(text: str, limit: int = 1200) -> str:
    """Normalize whitespace and limit text around its midpoint"""
    normalized = " ".join(text.split())

    if len(normalized) <= limit:
        return normalized

    midpoint = limit // 2
    return normalized[:midpoint].rstrip() + " … " + normalized[-midpoint:].lstrip()


def _extract_file_mentions(text: str) -> list[str]:
    """Extract unique project file paths in encounter order"""
    seen: set[str] = set()
    paths: list[str] = []
    # Match files beneath the src, tests, docs, or scripts project directories
    matches = re.findall(
        pattern=r"\b(?:src|tests|docs|scripts)/[A-Za-z0-9_./-]+\.[A-Za-z0-9_]+",
        string=text,
    )

    for match in matches:
        if match in seen:
            continue

        seen.add(match)
        paths.append(match)

    return paths


def _collect_errors(messages: list[Message]) -> str:
    """Collect recent message content that reports failures"""
    rows: list[str] = []

    for message in messages[-20:]:
        content = message.content
        lowered = content.lower()

        if "error" in lowered or "failed" in lowered or "traceback" in lowered:
            rows.append(f"- {_trim(text=content, limit=700)}")

    if rows:
        return "\n".join(rows)

    return "(none captured yet)"


def _task_spec(user_messages: list[Message]) -> str:
    """Combine the initial user request with the latest correction"""

    if not user_messages:
        return ""

    initial = _trim(text=user_messages[0].content)
    latest = _trim(text=user_messages[-1].content)

    if not latest or latest == initial:
        return initial

    return f"{initial}\n\nLatest user update: {latest}"


def _truncate_notes(text: str) -> str:
    """Retain the beginning and end of notes that exceed the size limit"""

    if len(text) <= _MAX_NOTE_CHARS:
        return text

    marker = "\n\n[... session notes truncated ...]\n\n"
    head_length = 6000
    tail_length = max(_MAX_NOTE_CHARS - head_length - len(marker), 0)
    return text[:head_length].rstrip() + marker + text[-tail_length:].lstrip()


def format_session_notes_block(session_dir: str | Path | None) -> str:
    """Format nonempty saved notes for model context"""

    if session_dir is None:
        return ""

    path = notes_path(session_dir=session_dir)

    if not path.exists():
        return ""

    text = path.read_text(encoding="utf-8").strip()

    if not text:
        return ""

    return (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "SESSION NOTES (continuity for long tasks)\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n" + _truncate_notes(text=text)
    )


def save_session_notes(session: Session) -> None:
    """Generate and atomically save continuity notes from a session"""
    path = notes_path(session_dir=session.dir)
    messages = list(session.messages)
    user_messages = [message for message in messages if message.role == "user"]
    assistant_messages = [message for message in messages if message.role == "assistant"]
    tool_messages = [message for message in messages if message.role == "tool_result"]

    title = session.title

    if not title:
        if user_messages:
            title = user_messages[0].content[:80]
        else:
            title = "Untitled session"

    current = ""

    if assistant_messages:
        current = _trim(text=assistant_messages[-1].content)

    worklog: list[str] = []

    for message in messages[-12:]:
        if message.role not in ("user", "assistant", "tool_result"):
            continue

        content = _trim(text=message.content, limit=500)

        if content:
            worklog.append(f"- {message.role}: {content}")

    verification: list[str] = []

    for message in tool_messages[-6:]:
        upper_content = message.content.upper()

        if (
            "VERDICT:" in upper_content
            or "PYTEST" in upper_content
            or "LSP_DIAGNOSTICS" in upper_content
            or "ERROR" in upper_content
        ):
            verification.append(f"- {_trim(text=message.content, limit=700)}")

    recent_content = "\n".join(message.content for message in messages[-20:])
    files = _extract_file_mentions(text=recent_content)
    file_rows = "\n".join(f"- `{file_path}`" for file_path in files[:40])

    if not file_rows:
        file_rows = "(none captured yet)"

    verification_rows = "\n".join(verification)

    if not verification_rows:
        verification_rows = "(no verification captured yet)"

    worklog_rows = "\n".join(worklog)

    if not worklog_rows:
        worklog_rows = "(empty)"

    task_spec = _task_spec(user_messages=user_messages)

    if not task_spec:
        task_spec = "(no user request recorded yet)"

    if not current:
        current = "(no assistant work recorded yet)"

    text = f"""# Session Title
_A short and distinctive 5-10 word descriptive title for the session_
{_trim(text=title, limit=180)}

# Current State
_What is actively being worked on right now? Pending tasks and immediate next steps_
{current}

# Task specification
_What did the user ask to build or investigate? Important constraints and decisions_
{task_spec}

# Files and Functions
_Important files/functions touched or discovered, and why they matter_
{file_rows}

# Workflow
_Commands/checks usually run and how to interpret them_
Use project-local commands via `uv`. Prefer targeted `python3 -c` checks for new behavior and run the relevant test subset before final reporting

# Errors & Corrections
_Errors encountered, user corrections, failed approaches to avoid_
{_collect_errors(messages=messages)}

# Verification
_Checks run, verifier verdicts, remaining gaps_
{verification_rows}

# Worklog
_Step-by-step terse worklog_
{worklog_rows}
"""
    atomic_write_text(path=path, text=_truncate_notes(text=text))
