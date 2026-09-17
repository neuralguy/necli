"""Aggregate local usage metrics from persisted sessions

Functions:
    collect_metrics: Calculate conversation, tool, error, timing, and overlap metrics
"""

from __future__ import annotations

import datetime
import json


def collect_metrics(loaded: list[dict]) -> dict:
    """Aggregate local usage metrics from persisted sessions"""
    total_user = 0
    total_assistant = 0
    total_tool_results = 0
    tool_counts: dict[str, int] = {}
    error_kinds: dict[str, int] = {}
    error_hits = 0
    active_days: set[str] = set()
    first_ts: float | None = None
    last_ts: float | None = None
    user_msg_lengths: list[int] = []
    hour_counts: dict[int, int] = {}
    session_spans: list[tuple[float, float]] = []
    session_sizes: list[int] = []

    for item in loaded:
        session_first: float | None = None
        session_last: float | None = None
        session_user_messages = 0

        for message in item["session"].messages:
            if message.timestamp:
                if first_ts is None:
                    first_ts = message.timestamp
                else:
                    first_ts = min(first_ts, message.timestamp)

                if last_ts is None:
                    last_ts = message.timestamp
                else:
                    last_ts = max(last_ts, message.timestamp)

                if session_first is None:
                    session_first = message.timestamp
                else:
                    session_first = min(session_first, message.timestamp)

                if session_last is None:
                    session_last = message.timestamp
                else:
                    session_last = max(session_last, message.timestamp)

                active_days.add(
                    datetime.datetime.fromtimestamp(message.timestamp).date().isoformat()
                )

            if message.role == "user":
                total_user += 1
                session_user_messages += 1
                user_msg_lengths.append(len(message.content))

                if message.timestamp:
                    message_hour = datetime.datetime.fromtimestamp(message.timestamp).hour
                    hour_counts[message_hour] = hour_counts.get(message_hour, 0) + 1
            elif message.role == "assistant":
                total_assistant += 1
            elif message.role == "tool_call":
                try:
                    native_calls = json.loads(s=message.content)
                except json.JSONDecodeError:
                    native_calls = []

                if isinstance(native_calls, list):
                    for call in native_calls:
                        if not isinstance(call, dict):
                            continue

                        call_name = str(call.get("name", "")).strip()

                        if call_name:
                            tool_counts[call_name] = tool_counts.get(call_name, 0) + 1
            elif message.role == "tool_result":
                total_tool_results += 1

                for line in message.content.splitlines():
                    normalized_line = line.lower()

                    if "traceback" in normalized_line:
                        kind = "Traceback"
                    elif (
                        "command not found" in normalized_line or "no such file" in normalized_line
                    ):
                        kind = "Command/File not found"
                    elif "permission denied" in normalized_line:
                        kind = "Permission denied"
                    elif "not found" in normalized_line:
                        kind = "Not found"
                    elif "error" in normalized_line or "✗" in line:
                        kind = "Other error"
                    else:
                        continue

                    error_kinds[kind] = error_kinds.get(kind, 0) + 1
                    error_hits += 1

        if session_user_messages:
            session_sizes.append(session_user_messages)

        if session_first and session_last:
            session_spans.append((session_first, session_last))

    span_days = 0

    if first_ts and last_ts:
        span_days = int((last_ts - first_ts) // 86_400) + 1

    session_spans.sort()
    overlap_events = 0

    if session_spans:
        latest_end = session_spans[0][1]

        for session_start, session_end in session_spans[1:]:
            if session_start <= latest_end:
                overlap_events += 1

            latest_end = max(latest_end, session_end)

    top_tools = sorted(tool_counts.items(), key=lambda item: item[1], reverse=True)
    top_errors = sorted(error_kinds.items(), key=lambda item: item[1], reverse=True)
    avg_user_len = 0

    if user_msg_lengths:
        avg_user_len = round(number=sum(user_msg_lengths) / len(user_msg_lengths))

    avg_session_size = 0

    if session_sizes:
        avg_session_size = round(
            number=sum(session_sizes) / len(session_sizes),
            ndigits=1,
        )

    msgs_per_day = 0

    if active_days:
        msgs_per_day = round(
            number=total_user / len(active_days),
            ndigits=1,
        )

    time_of_day = [
        (label, sum(hour_counts.get(hour, 0) for hour in hours))
        for label, hours in (
            ("Morning (6-12)", range(6, 12)),
            ("Afternoon (12-18)", range(12, 18)),
            ("Evening (18-24)", range(18, 24)),
            ("Night (0-6)", range(6)),
        )
    ]

    return {
        "total_sessions": len(loaded),
        "total_user": total_user,
        "total_assistant": total_assistant,
        "total_tool_results": total_tool_results,
        "total_tool_calls": sum(tool_counts.values()),
        "tool_counts": dict(top_tools),
        "top_tools": top_tools[:10],
        "error_kinds": top_errors[:8],
        "error_hits": error_hits,
        "active_days": len(active_days),
        "span_days": span_days,
        "avg_user_len": avg_user_len,
        "avg_session_size": avg_session_size,
        "msgs_per_day": msgs_per_day,
        "overlap_events": overlap_events,
        "time_of_day": time_of_day,
        "first_ts": first_ts,
        "last_ts": last_ts,
    }
