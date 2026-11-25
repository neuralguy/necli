import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from necli.application.agent.subagents.activity import SubagentActivity
from necli.application.sessions import event_recorder
from necli.application.sessions import session as aggregate
from necli.bootstrap.session import create_session_service
from necli.core.models import session as messages
from necli.core.models.agent_events import SubagentProgressEvent, SubagentRunStarted
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import CompositeEventSink
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.interfaces.cli.commands.export import build_export_markdown
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings


def _events(*, workers: int, iterations: int) -> list[SubagentProgressEvent]:
    """Build interleaved worker events with reused call IDs and common completion times"""
    events = []

    for iteration in range(iterations):
        calls = [ToolCall(id="same", tool_name="shell", command="pwd", args={"command": "pwd", "sample": [index, iteration]}) for index in range(workers)]

        for index, call in enumerate(calls):
            events.append(SubagentProgressEvent(run_id="bench", index=index, kind="usage", iteration=iteration, model_label="gpt-5.6-sol", usage={"input_tokens": 240, "output_tokens": 60, "cache_read_tokens": 120}))
            events.append(SubagentProgressEvent(run_id="bench", index=index, kind="tool_started", call=call, model_label="gpt-5.6-sol"))

        for index, call in reversed(list(enumerate(calls))):
            result = ToolResult(name="shell", status="ok", output=f"/project/worker-{index}/{iteration}\n" * 30)
            events.append(SubagentProgressEvent(run_id="bench", index=index, kind="tool_finished", call=call, result=result, model_label="gpt-5.6-sol"))

    return events


def _measure(*, root: Path, turns: int, workers: int, iterations: int) -> dict:
    """Time real session persistence and fingerprint the reloaded archive and export"""
    service = create_session_service(root=root, pricing=ModelPricingCatalog(), token_counter=SimpleNamespace(count=lambda *, text, model="": len(text)))
    session = service.create(working_dir="/project")
    session.id = "subagent_benchmark"
    session.created_at = 1750000000.0
    session.updated_at = session.created_at
    session.on_message = None

    for index in range(turns):
        session.add_user_message(content=f"Question {index}\n" + "Long conversation input\n" * 20)
        session.add_assistant_message(content=f"Answer {index}\n" + "Long conversation reply\n" * 32, model="gpt-5.6-sol")

    service.track(session=session)
    latest = session.add_user_message(content="Inspect this new request")
    original_tokens = latest.tokens
    session.add_assistant_message(content="I will ask the workers", model="gpt-5.6-sol", usage={"input": 2 * session.context_tokens, "output": 6})
    recorder = event_recorder.TypedEventRecorder(session=session, save_session=service.save, append_event=service.append_event)
    activity = SubagentActivity()
    activity.bind_session(session=session, save_session=service.save)
    projection = CliAgentProjection()
    projection.session = session
    projection.save_session = service.save
    sink = CompositeEventSink(sinks=(activity, recorder, projection))
    settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda *, key, default=None: default), file=root / "ui.toml")
    sink.emit(event=SubagentRunStarted(run_id="bench", tasks=tuple(SubagentTask(prompt="Inspect a directory", role="research") for _ in range(workers)), model_labels=("gpt-5.6-sol",) * workers, controls=(None,) * workers))
    events = _events(workers=workers, iterations=iterations)

    with use_ui_settings(settings=settings):
        print(f"BEGIN {turns} {workers} {len(events)}", flush=True)
        started = perf_counter()

        for event in events:
            sink.emit(event=event)

        duration = perf_counter() - started
        print("END", flush=True)
    directory = service.location(session=session)
    notes = (directory / "session_notes.md").read_text(encoding="utf-8")
    reopened = create_session_service(root=root, pricing=ModelPricingCatalog(), token_counter=service.token_counter)
    loaded = reopened.load(session_id=session.id)
    export = build_export_markdown(session=loaded)
    history = [message.to_dict() for message in loaded.messages]
    return {
        "turns": turns,
        "workers": workers,
        "events": len(events),
        "ms": round(duration * 1000, 3),
        "reconciled_tokens": [original_tokens, latest.tokens, loaded.messages[-2].tokens],
        "provider_input": loaded.last_provider_input,
        "usage": [loaded.subagent_input_tokens, loaded.subagent_output_tokens, loaded.subagent_cache_read_tokens],
        "notes_include_new_request_before_load": "Inspect this new request" in notes,
        "history_sha256": hashlib.sha256(string=json.dumps(obj=history, ensure_ascii=False).encode()).hexdigest(),
        "export_sha256": hashlib.sha256(string=export.encode()).hexdigest(),
    }


def main() -> None:
    """Repeat each workload without model requests and print median elapsed time"""
    parser = argparse.ArgumentParser(description="Benchmark synchronous subagent session writes")
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    logger.remove()
    clock = SimpleNamespace(time=lambda: 1750000000.0)

    with patch.object(target=event_recorder, attribute="time", new=clock), patch.object(target=aggregate, attribute="time", new=clock), patch.object(target=messages, attribute="time", new=clock):
        for turns, workers, iterations in ((120, 4, 8), (400, 8, 5), (800, 12, 4)):
            samples = []

            for _ in range(args.runs):
                with TemporaryDirectory(prefix="subagent-journal-bench-") as name:
                    samples.append(_measure(root=Path(name), turns=turns, workers=workers, iterations=iterations))

            result = {**samples[0], "ms": median(data["ms"] for data in samples), "runs_ms": [data["ms"] for data in samples]}
            print(json.dumps(obj=result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
