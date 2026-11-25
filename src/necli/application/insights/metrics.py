from __future__ import annotations

import datetime
import json
import statistics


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
    daily: dict[str, list] = {}
    directories: dict[str, list] = {}
    models: dict[str, int] = {}
    samples: dict[str, list] = {key: [] for key in (
        "messages", "requests", "tools", "input_tokens", "output_tokens",
        "cache_read_tokens", "duration",
    )}
    subagent_input = 0
    subagent_output = 0
    delegation_sessions = 0

    for item in loaded:
        session_first: float | None = None
        session_last: float | None = None
        session_user_messages = 0
        session_tools = 0
        session_requests = 0
        session_duration = 0.0
        has_duration = False
        delegated = False
        session_days: set[str] = set()
        session_models = set(item["meta"].get("models", []))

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

                date = datetime.datetime.fromtimestamp(
                    timestamp=message.timestamp, tz=datetime.timezone.utc,
                ).date().isoformat()
                active_days.add(date)
                day = daily.setdefault(date, [date, 0, 0, 0])

                if date not in session_days:
                    day[2] += 1
                    session_days.add(date)

                if message.role == "user":
                    day[1] += 1

                if message.role == "assistant" and message.usage:
                    day[3] += message.usage.get("input", 0) + message.usage.get("output", 0)

            if message.role == "user":
                total_user += 1
                session_user_messages += 1
                user_msg_lengths.append(len(message.content))

                if message.timestamp:
                    message_hour = datetime.datetime.fromtimestamp(
                        timestamp=message.timestamp, tz=datetime.timezone.utc,
                    ).hour
                    hour_counts[message_hour] = hour_counts.get(message_hour, 0) + 1
            elif message.role == "assistant":
                total_assistant += 1
                session_requests += 1

                if message.model:
                    session_models.add(message.model)

                if message.duration is not None:
                    session_duration += message.duration
                    has_duration = True
            elif message.role == "tool_call":
                native_calls = message.tool_calls

                if not native_calls:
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
                            session_tools += 1

                            if call_name == "subagent":
                                delegated = True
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

        session_sizes.append(session_user_messages)
        samples["messages"].append(session_user_messages)
        samples["requests"].append(session_requests)
        samples["tools"].append(session_tools)

        if has_duration:
            samples["duration"].append(session_duration)

        metadata = item["meta"]

        if "input_tokens" in metadata:
            samples["input_tokens"].append(metadata["input_tokens"] - metadata.get("cache_read_tokens", 0))

        for key in ("output_tokens", "cache_read_tokens"):
            if key in metadata:
                samples[key].append(metadata[key])

        directory = metadata.get("working_dir") or ""
        directory_row = directories.setdefault(directory, [directory, 0, 0, 0, 0])
        directory_row[1] += 1
        directory_row[2] += session_user_messages

        if "input_tokens" in metadata and "output_tokens" in metadata:
            directory_row[3] += metadata["input_tokens"] + metadata["output_tokens"]
            directory_row[4] += 1

        for model in session_models:
            models[model] = models.get(model, 0) + 1

        subagent_input += metadata.get("subagent_input_tokens", 0) - metadata.get("subagent_cache_read_tokens", 0)
        subagent_output += metadata.get("subagent_output_tokens", 0)

        if delegated:
            delegation_sessions += 1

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

    session_metrics = {}

    for key, values in samples.items():
        if values:
            session_metrics[key] = [
                len(values), sum(values), statistics.mean(data=values),
                statistics.median(data=values), min(values), max(values),
            ]
        else:
            session_metrics[key] = [0, None, None, None, None, None]

    return {
        "daily": sorted(daily.values()),
        "directories": sorted(directories.values(), key=lambda row: row[1], reverse=True),
        "models": sorted(models.items(), key=lambda row: row[1], reverse=True),
        "session_metrics": session_metrics,
        "distribution": [
            sum(size == 0 for size in session_sizes),
            sum(size == 1 for size in session_sizes),
            sum(2 <= size <= 5 for size in session_sizes),
            sum(6 <= size <= 20 for size in session_sizes),
            sum(size > 20 for size in session_sizes),
        ],
        "delegation_sessions": delegation_sessions,
        "subagent_input": subagent_input,
        "subagent_output": subagent_output,
        "subagent_coverage": sum(
            "subagent_input_tokens" in item["meta"] and "subagent_output_tokens" in item["meta"]
            for item in loaded
        ),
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
