from __future__ import annotations

import json

from necli.application.sessions.service import SessionService


def load_all_sessions(*, sessions: SessionService) -> list[dict]:
    """Load every persisted session with its metadata in newest-first order"""
    loaded: list[dict] = []

    for metadata in sessions.list_sessions(limit=0):
        session = sessions.load(session_id=metadata["id"])

        if session is None:
            continue

        loaded.append({"meta": metadata, "session": session})

    return loaded


def build_transcript(loaded: list[dict]) -> str:
    """Build a bounded transcript with recent sessions nearest the model instruction"""
    blocks: list[str] = []

    for item in loaded:
        lines = [
            (
                f"### SESSION {item['meta'].get('id', '')[:12]} — "
                f"{item['meta'].get('title', '') or '(no title)'}"
            )
        ]

        for message in item["session"].messages:
            if message.role == "user":
                lines.append(f"USER: {' '.join(message.content.split())[:1200]}")
            elif message.role == "assistant":
                content = " ".join(message.content.split())[:800]

                if content:
                    lines.append(f"AGENT: {content}")
            elif message.role == "tool_call":
                calls = message.tool_calls

                if not calls:
                    try:
                        calls = json.loads(s=message.content)
                    except json.JSONDecodeError:
                        calls = []

                if isinstance(calls, list):
                    names = []

                    for call in calls:
                        if not isinstance(call, dict):
                            continue

                        name = str(call.get("name", "")).strip()

                        if name:
                            names.append(name)

                    if names:
                        lines.append(f"TOOLS: {', '.join(names[:12])}")
            elif message.role == "tool_result":
                first_line = message.content.strip().split(sep="\n", maxsplit=1)[0][:200]
                lines.append(f"RESULT: {first_line}")

        blocks.append("\n".join(lines))

    transcript = "\n\n".join(reversed(blocks))
    max_chars = 1_000_000

    if len(transcript) > max_chars:
        transcript = f"…(old sessions truncated)…\n{transcript[-max_chars:]}"

    return transcript
