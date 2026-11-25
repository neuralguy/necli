import json
import os
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import BinaryIO

from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.persistence.atomic import (
    atomic_write_json,
    atomic_write_text,
    sync_directory,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def lock_file(*, path: Path) -> Iterator[None]:
    """Serialize cross-process writers using a dedicated lock file"""
    with path.open(mode="a+b") as stream:
        if os.name == "nt":
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)

        yield


def lock_journal(*, directory: Path) -> AbstractContextManager[None]:
    """Serialize journal writers and snapshot publication"""
    return lock_file(path=directory / "journal.lock")


def read_events(*, directory: Path, include_worker_tools: bool = True, include_checkpoint: bool = False) -> Iterator[dict]:
    """Read complete records, omitting large worker payloads for metadata queries"""
    path = directory / "journal.jsonl"

    if not path.exists():
        return

    with path.open(mode="rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                logger.warning(f"session journal has an interrupted final write: {path}")
                return

            if not include_worker_tools and line.startswith((b'{"kind":"subagent_tool_started",', b'{"kind":"subagent_tool_finished",', b'{"kind":"subagent_run_finished",')):
                continue

            event = json.loads(s=line)

            if include_checkpoint or event["kind"] != "checkpoint":
                yield event


def _line(*, event: dict, position: int) -> str:
    """Encode a record with its sequence at the end for bounded append reads"""
    data = {**event}
    data.pop("position", None)
    data["position"] = position
    return json.dumps(obj=data, ensure_ascii=False, separators=(",", ":")) + "\n"


def _end_position(*, stream: BinaryIO, size: int) -> int:
    """Read the final committed sequence without decoding the preceding payload"""
    stream.seek(max(0, size - 64))
    suffix = stream.read().rsplit(b"\n", 2)[-2].rpartition(b',"position":')[2]

    if suffix.endswith(b"}") and suffix[:-1].isdigit():
        return int(suffix[:-1])

    return 0


def append_events(*, directory: Path, events: tuple[dict, ...]) -> int:
    """Append ordered records and synchronize the batch without serializing the archive"""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "journal.jsonl"

    with lock_journal(directory=directory):
        history = directory / "history.json"

        if not history.exists():
            atomic_write_json(path=history, data={**events[0].get("metadata", {}), "messages": []})

        with path.open(mode="a+b", buffering=0) as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            position = 0

            if size:
                stream.seek(-1, os.SEEK_END)

                if stream.read(1) != b"\n":
                    logger.warning(f"session journal discarding an interrupted final write: {path}")

                    while size:
                        start = max(0, size - 8192)
                        stream.seek(start)
                        block = stream.read(size - start)
                        boundary = block.rfind(b"\n")

                        if boundary >= 0:
                            size = start + boundary + 1
                            break

                        size = start

                    stream.truncate(size)

                if size:
                    position = _end_position(stream=stream, size=size)

            data = "".join(
                _line(event=event, position=sequence)
                for sequence, event in enumerate(events, start=position + 1)
            ).encode(encoding="utf-8")

            try:
                if stream.write(data) != len(data):
                    raise OSError(f"Incomplete journal batch write: {path}")

                os.fsync(stream.fileno())

                if not size:
                    sync_directory(directory=directory)
                    sync_directory(directory=directory.parent)
            except OSError:
                stream.truncate(size)
                raise

    return position + len(events)


def unresolved_events(*, events: Iterable[dict]) -> tuple[dict | None, dict[str, dict]]:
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


def compact_events(*, directory: Path, events: list[dict], messages: list[dict], position: int, saved_subagent_runs: set[str]) -> None:
    """Retain unresolved main activity and every event beyond the snapshot boundary"""
    path = directory / "journal.jsonl"

    if not path.exists():
        return

    stream, pending = unresolved_events(events=(event for event in events if event.get("position", 0) <= position))
    results = {result.get("source_call_id", result.get("execution_record", {}).get("call", {}).get("id")) for message in messages for result in message.get("tool_results", [])}
    results.update(call_id for message in messages for call_id in message.get("archived_result_ids", []))
    retained = [event for call_id, event in pending.items() if call_id not in results]

    if stream is not None and not any(message["id"] == stream["id"] for message in messages):
        retained.insert(0, stream)

    for event in events:
        if event["kind"] == "subagent_run_finished":
            if event["run_id"] not in saved_subagent_runs:
                retained.append(event)
        elif event["kind"] != "checkpoint" and event.get("position", 0) > position:
            retained.append(event)
    watermark = max(position, max((event.get("position", 0) for event in events), default=0))
    retained.append({"kind": "checkpoint", "position": watermark})
    text = "".join(_line(event=event, position=event.get("position", 0)) for event in retained)
    atomic_write_text(path=path, text=text)
    sync_directory(directory=directory)


def unapplied_progress(*, events: Iterable[dict], position: int) -> Iterator[dict]:
    """Yield worker events not included in the supplied snapshot"""
    return (event for event in events if event["kind"] in {"subagent_tool_started", "subagent_tool_finished", "subagent_usage"} and event["position"] > position)


def recover_history(*, events: list[dict], data: dict) -> dict:
    """Merge incremental messages and interrupted activity into the stored archive"""
    messages = list(data.get("messages", []))
    by_id = {message.get("id"): message for message in messages}
    position = data.get("journal_position", 0)

    for event in events:
        if event["kind"] != "message":
            continue

        message = event["message"]

        if event.get("position", 0) > position:
            for message_id, tokens in event.get("token_updates", {}).items():
                by_id[message_id]["tokens"] = tokens

        if message["id"] not in by_id:
            messages.append(message)
            by_id[message["id"]] = message
            data.update(event["metadata"])

    stream, pending = unresolved_events(events=events)
    results = {result.get("source_call_id", result.get("execution_record", {}).get("call", {}).get("id")) for message in messages for result in message.get("tool_results", [])}

    results.update(call_id for message in messages for call_id in message.get("archived_result_ids", []))

    if stream is not None and stream["id"] not in by_id and (stream["text"] or stream["reasoning"]):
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
