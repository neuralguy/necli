import json
import os
from collections.abc import Iterator
from pathlib import Path

from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.persistence.atomic import atomic_write_json, atomic_write_text


def read_events(*, directory: Path) -> Iterator[dict]:
    """Read committed lines and report an incomplete final write after termination"""
    path = directory / "journal.jsonl"

    if not path.exists():
        return

    with path.open(mode="rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                logger.warning(f"session journal has an interrupted final write: {path}")
                return

            yield json.loads(s=line)


def append_event(*, directory: Path, event: dict) -> None:
    """Append and synchronize one record without serializing the conversation archive"""
    directory.mkdir(parents=True, exist_ok=True)
    history = directory / "history.json"

    if not history.exists():
        atomic_write_json(path=history, data={**event.get("metadata", {}), "messages": []})

    path = directory / "journal.jsonl"
    payload = json.dumps(obj=event, ensure_ascii=False).encode(encoding="utf-8") + b"\n"

    with path.open(mode="a+b") as stream:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()

        if size:
            stream.seek(-1, os.SEEK_END)

            if stream.read(1) != b"\n":
                logger.warning(f"session journal discarding an interrupted final write: {path}")
                position = size

                while position:
                    start = max(0, position - 8192)
                    stream.seek(start)
                    block = stream.read(position - start)
                    boundary = block.rfind(b"\n")

                    if boundary >= 0:
                        stream.truncate(start + boundary + 1)
                        break

                    position = start
                else:
                    stream.truncate(0)

        stream.seek(0, os.SEEK_END)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def unresolved_events(*, events: Iterator[dict]) -> tuple[dict | None, dict[str, dict]]:
    """Retain only the latest unfinished response and per-call execution outcomes"""
    pending = {}
    stream = None

    for event in events:
        kind = event["kind"]

        if kind == "message":
            message = event["message"]

            if message["role"] == "assistant":
                stream = None

            for result in message.get("tool_results", []):
                call_id = result.get("source_call_id", result.get("execution_record", {}).get("call", {}).get("id"))
                pending.pop(call_id, None)

        elif kind in {"stream", "response"}:
            stream = event

            for call in event.get("calls", []):
                pending.setdefault(call["id"], {"kind": "tool_started", "call": call, "timestamp": event["timestamp"]})

        elif kind == "tool_started":
            pending.setdefault(event["call"]["id"], event)
        elif kind == "tool_finished":
            pending[event["call"]["id"]] = event

    return stream, pending


def compact_events(*, directory: Path, messages: list[dict]) -> None:
    """Atomically retain only activity absent from the completed archive snapshot"""
    path = directory / "journal.jsonl"

    if not path.exists():
        return

    stream, pending = unresolved_events(events=read_events(directory=directory))
    results = {result.get("source_call_id", result.get("execution_record", {}).get("call", {}).get("id")) for message in messages for result in message.get("tool_results", [])}
    results.update(call_id for message in messages for call_id in message.get("archived_result_ids", []))
    retained = [event for call_id, event in pending.items() if call_id not in results]

    if stream is not None and not any(message["id"] == stream["id"] for message in messages):
        retained.insert(0, stream)

    atomic_write_text(path=path, text="".join(json.dumps(obj=event, ensure_ascii=False) + "\n" for event in retained))


def recover_history(*, directory: Path, data: dict) -> dict:
    """Merge incremental messages and interrupted activity into the stored archive"""
    messages = list(data.get("messages", []))
    ids = {message.get("id") for message in messages}

    for event in read_events(directory=directory):
        if event["kind"] != "message":
            continue

        message = event["message"]

        if message["id"] not in ids:
            messages.append(message)
            ids.add(message["id"])
            data.update(event["metadata"])

    stream, pending = unresolved_events(events=read_events(directory=directory))
    results = {result.get("source_call_id", result.get("execution_record", {}).get("call", {}).get("id")) for message in messages for result in message.get("tool_results", [])}

    results.update(call_id for message in messages for call_id in message.get("archived_result_ids", []))

    if stream is not None and stream["id"] not in ids and (stream["text"] or stream["reasoning"]):
        content = stream["text"]

        if stream["kind"] == "stream":
            content = f"{content}\n\n[Interrupted]"

        messages.append({"id": stream["id"], "role": "assistant", "content": content, "reasoning": stream["reasoning"], "model": stream["model"], "timestamp": stream["timestamp"], "usage": stream.get("usage"), "tokens": stream.get("usage", {}).get("output")})

    for call_id, event in pending.items():
        if call_id in results:
            continue

        call = event["call"]
        result = event.get("result")

        if result is None:
            result = {"name": call["name"], "status": "error", "exit_code": 1, "output": "Interrupted by process termination. Execution outcome is unknown. Do not retry automatically", "source_call_id": call_id}

        for message in messages:
            if message.get("tool_calls"):
                message["tool_calls"] = [recorded for recorded in message["tool_calls"] if recorded["id"] != call_id]

        messages.append({"id": f"recovered-call-{call_id}", "role": "tool_call", "content": "", "tool_calls": [call], "timestamp": event["timestamp"]})
        messages.append({"id": f"recovered-result-{call_id}", "role": "tool_result", "content": "", "tool_results": [result], "timestamp": event["timestamp"]})

    data["messages"] = messages
    return data
