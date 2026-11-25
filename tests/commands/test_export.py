from __future__ import annotations

import json
import os
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.application.sessions.compression import CompressionService
from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.application.sessions.session import Session as SessionAggregate
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.interfaces.cli.commands.definitions.session import export
from necli.interfaces.cli.commands.export import build_export_markdown
from necli.interfaces.cli.ui import clipboard_copy
from necli.interfaces.cli.ui.agent.replay import build_session_render_store


class TestTokenCounter:
    """Inject a deterministic local estimate; export tests do not need tiktoken."""

    def count(self, *, text, model=""):
        return max(1, len(text) // 4)


class ExportPricing:
    """Provide deterministic prices for export accounting"""

    def get_pricing(self, *, model: str) -> tuple[float, float]:
        """Return prices for the main agent and its worker"""
        return {"main": (2.0, 4.0), "worker": (1.0, 3.0)}[model]


Session = partial(SessionAggregate, pricing=ModelPricingCatalog(), token_counter=TestTokenCounter())


@pytest.fixture
def redirect_sessions_dir(tmp_path: Path):
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    return sessions_dir


def _session_with_dialogue(session_id: str) -> Session:
    session = Session(session_id=session_id, working_dir="/tmp")
    session.add_user_message(content="Fix the bug", model="")
    session.add_assistant_message(
        content="The fix is applied.",
        model="gpt-5.6-sol",
        duration=2.0,
        usage={"input": 2000, "output": 100, "cache_read": 1500},
    )
    return session


def test_export_renders_user_and_assistant_blocks(redirect_sessions_dir: Path) -> None:
    session = _session_with_dialogue("export_blocks_probe")
    markdown = build_export_markdown(session=session)

    assert markdown.startswith("# Fix the bug\n")
    assert "**Session ID:** export_blocks_probe" in markdown
    assert "**Tokens:** ↑500 in · ↓100 out · ♻1.5K cache · 2.1K total" in markdown
    assert "## User\n\nFix the bug" in markdown
    assert "## Assistant (gpt-5.6-sol · 2s · ♻1.5K ↑500 ↓100)" in markdown
    assert "The fix is applied." in markdown


def test_export_worked_summary_after_answer(redirect_sessions_dir: Path, bound_ui_settings) -> None:
    """Export saved working statistics after the assistant answer"""
    session = _session_with_dialogue("export_worked_probe")
    session.add_worked_message(content=json.dumps({
        "model": "model-name", "elapsed": 2, "outcome": "worked",
        "ai_requests": 2, "calls": 3, "input_tokens": 100, "cache_read_tokens": 40,
        "output_tokens": 20, "output_estimated": True,
        "subagent_ai_requests": 1, "subagent_calls": 2, "subagent_input_tokens": 30,
        "subagent_cache_read_tokens": 10, "subagent_output_tokens": 5,
    }))
    session.add_user_message(content="Next question")
    markdown = build_export_markdown(session=session)

    assert markdown.index("The fix is applied.") < markdown.index("(model-name) 2s") < markdown.index("Next question")
    assert "Main: 2 requests · 3 calls · ♻40 ↑60 ↓~20" in markdown
    assert "Subagents: 1 requests · 2 calls · ♻10 ↑20 ↓5" in markdown


def test_export_worked_summary_without_model_or_subagents(redirect_sessions_dir: Path, bound_ui_settings) -> None:
    """Export an interrupted round without inventing a model or subagent usage"""
    session = _session_with_dialogue("export_interrupted_probe")
    session.add_worked_message(content=json.dumps({"elapsed": 1, "outcome": "interrupted"}))
    markdown = build_export_markdown(session=session)

    assert "Main: 0 requests · 0 calls" in markdown
    assert "Subagents:" not in markdown


def test_export_tool_call_and_result_pairing(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="export_tool_probe", working_dir="/tmp")
    session.add_user_message(content="Run it", model="")
    session.add_tool_call_message(
        content=json.dumps([{"name": "shell", "args": {"command": "ls -la"}}]),
        model="",
    )
    session.add_tool_result(
        content="$ ls -la\nfile.txt\n[exit 0]",
        tool_results=[
            {
                "name": "shell",
                "status": "ok",
                "output": "file.txt",
                "exit_code": 0,
                "command": "ls -la",
            }
        ],
    )
    markdown = build_export_markdown(session=session)

    assert "**Tool: shell · ↑" in markdown
    assert "**Input:**" in markdown
    assert "**Output:**" in markdown
    assert '"command": "ls -la"' in markdown
    assert "file.txt" in markdown


def test_export_tool_result_without_call_uses_result_name(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="export_orphan_probe", working_dir="/tmp")
    session.add_user_message(content="Run it", model="")
    session.add_tool_result(content="$ ls\nfile\n[exit 0]")
    markdown = build_export_markdown(session=session)

    assert "**Tool: shell · ↑" in markdown


def test_export_skips_background_work_notifications(redirect_sessions_dir: Path) -> None:
    session = _session_with_dialogue("export_background_probe")
    session.add_user_message(content="[BACKGROUND WORK FINISHED] task done", model="")
    markdown = build_export_markdown(session=session)

    assert "[BACKGROUND WORK FINISHED]" not in markdown
    assert markdown.count("## User") == 1

    # New-format internal events are model-visible but not real user turns.
    from necli.application.prompts.runtime_events import format_runtime_event
    event = format_runtime_event("background_work_finished", "task done")
    session.add_runtime_event(content=event)
    markdown = build_export_markdown(session=session)
    assert event not in markdown
    assert markdown.count("## User") == 1
    replay = build_session_render_store(session=session)
    assert all(event not in str(item.payload) for item in replay.items)


@pytest.mark.parametrize("exit_code", [0, 3])
def test_export_background_completion_persists_without_drain(tmp_path: Path, exit_code: int) -> None:
    """Export real background output before delivery and after restoring the session"""
    service = create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=TestTokenCounter(),
    )
    session = Session(session_id="background_completion", working_dir=str(tmp_path))
    session.add_user_message(content="Run a background command")
    recorder = TypedEventRecorder(session=session, save_session=service.save)
    owner = BackgroundSupervisor(event_sink=recorder)
    command = f"python -c 'print(123456789); raise SystemExit({exit_code})'"

    try:
        job_id = owner.start_background(
            command=command, cwd=str(tmp_path), env=dict(os.environ), source_tool_call_id="shell-call",
        )
        owner.wait_background_result(job_id=job_id)
        completions = [message for message in session.messages if message.role == "background_result"]
        assert len(completions) == 1
        assert completions[0].tool_results[0]["exit_code"] == exit_code
        assert completions[0].tokens == 0
        markdown = build_export_markdown(session=session)
        assert "123456789" in markdown
        assert '"background": true' in markdown
        assert "**Tool: shell" in markdown
        assert len(build_session_render_store(session=session).items) == 2
        loaded = service.load(session_id=session.id)
        assert build_export_markdown(session=loaded) == markdown
        assert len(build_session_render_store(session=loaded).items) == 2
        owner.drain()
        assert len(session.messages) == 2
    finally:
        owner.close()


def test_export_empty_session_renders_header_only(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="export_empty_probe", working_dir="/tmp")
    markdown = build_export_markdown(session=session)

    assert markdown.startswith("# export_empty_probe\n")
    assert "**Session ID:** export_empty_probe" in markdown
    assert "**Tokens:** ↑0 in · ↓0 out · ♻0 cache · 0 total" in markdown
    assert "## User" not in markdown
    assert markdown.endswith("\n")


def test_export_fence_escapes_nested_fences(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="export_fence_probe", working_dir="/tmp")
    session.add_user_message(content="Run it", model="")
    session.add_tool_call_message(
        content=json.dumps([{"name": "shell", "args": {"command": "echo ```nested```"}}]),
        model="",
    )
    session.add_tool_result(
        content="```\nnested\n```",
        tool_results=[
            {
                "name": "shell",
                "status": "ok",
                "output": "```\nnested\n```",
                "exit_code": 0,
                "command": "echo",
            }
        ],
    )
    markdown = build_export_markdown(session=session)

    assert "````" in markdown


def test_export_compressed_dialogue_retains_full_markdown(redirect_sessions_dir: Path):
    """Export identical historical text before and after durable payload eviction"""
    session = _session_with_dialogue(session_id="export_archived")
    expected = build_export_markdown(session=session)
    service = create_session_service(root=redirect_sessions_dir, pricing=ModelPricingCatalog(), token_counter=TestTokenCounter())
    CompressionService(session=session).compress_reset(compressed_text="summary")
    service.save(session=session)
    restored = service.load(session_id=session.id)
    assert build_export_markdown(session=restored) == expected


def test_export_from_persisted_session_round_trip(redirect_sessions_dir: Path) -> None:
    session = _session_with_dialogue("export_persist_probe")
    create_session_service(
        root=redirect_sessions_dir, pricing=ModelPricingCatalog(), token_counter=TestTokenCounter()
    ).save(session=session)

    loaded = create_session_service(
        root=redirect_sessions_dir, pricing=ModelPricingCatalog(), token_counter=TestTokenCounter()
    ).load(session_id="export_persist_probe")
    markdown = build_export_markdown(session=loaded)

    assert loaded is not None
    assert markdown.startswith("# Fix the bug\n")
    assert "## User\n\nFix the bug" in markdown
    assert "## Assistant" in markdown
    assert "The fix is applied." in markdown
    assert "**Session ID:** export_persist_probe" in markdown


def test_export_legacy_text_tool_results(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="export_legacy_probe", working_dir="/tmp")
    session.add_user_message(content="Go", model="")
    session.add_tool_call_message(
        content=json.dumps([{"name": "grep", "args": {"pattern": "needle"}}]),
        model="",
    )
    session.add_tool_result(content="$ grep needle\nmatch\n[exit 0]")
    markdown = build_export_markdown(session=session)

    assert "**Tool: grep · ↑" in markdown
    assert '"pattern": "needle"' in markdown
    assert "match" in markdown


def test_export_json_tool_arguments_render_as_json(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="export_json_probe", working_dir="/tmp")
    session.add_user_message(content="Go", model="")
    session.add_tool_call_message(
        content=json.dumps([{"name": "read", "args": {"path": "/tmp/x.py"}}]),
        model="",
    )
    session.add_tool_result(
        content="content",
        tool_results=[
            {"name": "read", "status": "ok", "output": "content", "exit_code": 0, "command": ""}
        ],
    )
    markdown = build_export_markdown(session=session)

    assert "```json" in markdown
    assert '"path": "/tmp/x.py"' in markdown


def test_export_live_subagents_sort_by_completion(monkeypatch, tmp_path: Path) -> None:
    """Export live calls and interleave finished calls by their completion time"""
    session = Session(session_id="live_export", working_dir="/tmp")
    user = session.add_user_message(content="Start workers", model="")
    user.timestamp = 1.0
    service = create_session_service(
        root=tmp_path, pricing=ModelPricingCatalog(), token_counter=TestTokenCounter(),
    )
    service.track(session=session)
    recorder = TypedEventRecorder(session=session, save_session=service.save, append_event=service.append_event)
    clock = iter([9.0, 10.0, 11.0, 12.0, 14.0])
    monkeypatch.setattr("necli.application.sessions.event_recorder.time", SimpleNamespace(time=lambda: next(clock)))
    first = ToolCall(command="slow", tool_name="shell", args={"command": "slow"}, id="shared")
    second = ToolCall(command="fast", tool_name="shell", args={"command": "fast"}, id="shared")
    recorder.emit(event=SubagentProgressEvent(
        run_id="run", index=0, kind="usage", model_label="kimi-k3",
        usage={"input_tokens": 7400, "output_tokens": 277, "cache_read_tokens": 7000},
    ))
    recorder.emit(event=SubagentProgressEvent(
        run_id="run", index=0, kind="tool_started", call=first, model_label="kimi-k3",
    ))
    recorder.emit(event=SubagentProgressEvent(
        run_id="run", index=1, kind="tool_started", call=second, model_label="model-two",
    ))
    running = build_export_markdown(session=session)
    assert "kimi-k3" in running
    assert running.index('"slow"') < running.index('"fast"')
    assert running.count("· running**") == 2
    assert "**Output:**" not in running
    loaded = service.load(session_id=session.id)
    assert build_export_markdown(session=loaded) == running

    recorder.emit(event=SubagentProgressEvent(
        run_id="run", index=1, kind="tool_finished", call=second,
        result=ToolResult(name="shell", status="ok", output=""),
    ))
    intermediate = build_export_markdown(session=session)
    assert intermediate.index('"fast"') < intermediate.index('"slow"')
    assert "(no output)" in intermediate
    monkeypatch.setattr("necli.core.models.session.time", SimpleNamespace(time=lambda: 13.0))
    session.add_assistant_message(content="Main agent reply", model="main")
    recorder.emit(event=SubagentProgressEvent(
        run_id="run", index=0, kind="tool_finished", call=first,
        result=ToolResult(name="shell", status="error", output="slow failed"),
    ))
    finished = build_export_markdown(session=session)
    assert finished.index('"fast"') < finished.index("Main agent reply") < finished.index('"slow"')
    assert "slow failed" in finished
    assert "· running**" not in finished
    loaded = service.load(session_id=session.id)
    assert build_export_markdown(session=loaded) == finished
    assert len(session.messages) == 2


def test_export_preserves_calls_beyond_ui_limit_and_repeated_runs() -> None:
    """Keep every call and pair reused identifiers within their own run"""
    session = Session(session_id="many_export", working_dir="/tmp")
    recorder = TypedEventRecorder(session=session)

    for index in range(125):
        call = ToolCall(command="", tool_name="read", args={"path": f"file-{index}"}, id="reused")
        recorder.emit(event=SubagentProgressEvent(
            run_id="first", index=0, kind="tool_started", call=call, model_label="model",
        ))
        recorder.emit(event=SubagentProgressEvent(
            run_id="first", index=0, kind="tool_finished", call=call,
            result=ToolResult(name="read", status="ok", output=f"result-{index}"),
        ))

    recorder.emit(event=SubagentProgressEvent(
        run_id="second", index=0, kind="tool_started", call=call, model_label="other-model",
    ))
    markdown = build_export_markdown(session=session)
    assert markdown.count("## Subagent 1") == 126
    assert "result-0" in markdown
    assert "result-124" in markdown
    assert markdown.count("· running**") == 1
    assert len(session.subagent_activity) == 2


def test_export_equal_completion_times_keep_event_order(monkeypatch) -> None:
    """Preserve arrival order when multiple tools finish at the same time"""
    monkeypatch.setattr("necli.application.sessions.event_recorder.time", SimpleNamespace(time=lambda: 10.0))
    session = Session(session_id="equal_times", working_dir="/tmp")
    recorder = TypedEventRecorder(session=session)
    call = ToolCall(command="", tool_name="shell", args={}, id="same")

    for index in (0, 1):
        recorder.emit(event=SubagentProgressEvent(
            run_id="run", index=index, kind="tool_started", call=call,
        ))

    for index in (1, 0):
        recorder.emit(event=SubagentProgressEvent(
            run_id="run", index=index, kind="tool_finished", call=call,
            result=ToolResult(name="shell", status="ok", output=f"output-{index}"),
        ))

    markdown = build_export_markdown(session=session)
    assert markdown.index("output-1") < markdown.index("output-0")


def test_subagent_transcript_copy_is_independent() -> None:
    """Branch histories without sharing mutable tool arguments or results"""
    source = Session(session_id="source", working_dir="/tmp")
    recorder = TypedEventRecorder(session=source)
    call = ToolCall(command="", tool_name="read", args={"nested": {"value": "original"}})
    recorder.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="tool_started", call=call))
    call.args["nested"]["value"] = "changed"
    branch = Session(session_id="branch", working_dir="/tmp")
    branch.copy_history_from(source=source)
    branch.subagent_activity[0]["calls"][0]["args"]["nested"]["value"] = "branched"
    assert source.subagent_activity[0]["calls"][0]["args"]["nested"]["value"] == "original"


@pytest.mark.asyncio
async def test_export_command_copies_restored_total_cost(monkeypatch, tmp_path: Path, bound_ui_settings) -> None:
    """Copy the total main and subagent cost after restoring a session"""
    pricing = ExportPricing()
    counter = TestTokenCounter()
    session = SessionAggregate(session_id="cost_export", working_dir="/tmp", pricing=pricing, token_counter=counter)
    session.add_user_message(content="Run a worker", model="")
    session.add_assistant_message(
        content="Done", model="main", usage={"input": 100000, "output": 50000, "cache_read": 20000}
    )
    session.add_subagent_usage(input_tokens=100000, output_tokens=20000, cache_read_tokens=50000, model="worker")
    service = create_session_service(root=tmp_path, pricing=pricing, token_counter=counter)
    service.save(session=session)
    loaded = service.load(session_id=session.id)
    copied = []

    def available_clipboard(command: str) -> str | None:
        """Expose a clipboard tool without accessing the real clipboard"""
        if command == "wl-copy":
            return "/usr/bin/wl-copy"

        return None

    def capture_clipboard(*, args, **kwargs):
        """Capture the UTF-8 data passed to the clipboard subprocess"""
        copied.append((args, kwargs["input"].decode("utf-8")))
        return SimpleNamespace(returncode=0)

    def discard_renderable(*, renderable) -> None:
        """Avoid terminal output during the command check"""
        return None

    monkeypatch.setattr(target=clipboard_copy.shutil, name="which", value=available_clipboard)
    monkeypatch.setattr(target=clipboard_copy.subprocess, name="run", value=capture_clipboard)
    await export(context=SimpleNamespace(session=loaded, shell=SimpleNamespace(ui=SimpleNamespace(settings=bound_ui_settings), show_notice=discard_renderable)))

    assert len(copied) == 1
    command, markdown = copied[0]
    assert command == ["wl-copy"]
    assert markdown.startswith("# Run a worker\n")
    assert "**Session ID:** cost_export" in markdown
    assert "**Tokens:** ↑130.0K in · ↓70.0K out · ♻70.0K cache · 270.0K total" in markdown
    assert "**Total cost:** ≈$0.4790" in markdown
    assert "## Assistant (main · ♻20.0K ↑80.0K ↓50.0K)" in markdown
    assert "## User\n\nRun a worker" in markdown
    assert "## Assistant" in markdown


@pytest.mark.asyncio
async def test_export_command_copies_running_subagent(monkeypatch, bound_ui_settings) -> None:
    """Exercise the slash command while a subagent tool is still running"""
    session = Session(session_id="command_live", working_dir="/tmp")
    session.add_user_message(content="Run a worker", model="")
    recorder = TypedEventRecorder(session=session)
    recorder.emit(event=SubagentProgressEvent(
        run_id="run", index=0, kind="tool_started", model_label="kimi-k3",
        call=ToolCall(command="pwd", args={"command": "pwd"}),
    ))
    copied = []

    def capture_clipboard(*, text: str) -> None:
        """Capture the text passed to the system clipboard boundary"""
        copied.append(text)

    def discard_renderable(*, renderable) -> None:
        """Avoid terminal output during the command check"""
        return None

    monkeypatch.setattr("necli.interfaces.cli.commands.definitions.session.copy_to_clipboard", capture_clipboard)
    await export(context=SimpleNamespace(session=session, shell=SimpleNamespace(ui=SimpleNamespace(settings=bound_ui_settings), show_notice=discard_renderable)))
    assert len(copied) == 1
    assert "## Subagent 1 (kimi-k3)" in copied[0]
    assert '"command": "pwd"' in copied[0]
    assert "· running**" in copied[0]


