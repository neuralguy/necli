"""Fast terminal log views must not render invisible, unchanged history again."""
import asyncio
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.bootstrap.session import create_session_service
from necli.core.models.archive import ArchivedMapping
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.interfaces.cli.ui.agent.mentor_view import MentorOverlay
from necli.interfaces.cli.ui.agent.subagent_overlays import TasksOverlay
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer, ToolEvent
from necli.interfaces.cli.ui.agent.subagent_renderer import ExecutionLineCache, execution_lines
from necli.interfaces.cli.ui.agent.subagent_view import (
    _full_argument_lines,
    _wrap_preserve,
    SubagentTracker,
    SwarmOverlay,
)
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings


@pytest.fixture
def bound_ui(tmp_path):
    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    with use_ui_settings(settings=settings):
        yield settings


def rendered(buffer, width=90, full=False, cache=None):
    kw = dict(buffer=buffer, width=width, full=full, wrap_text=_wrap_preserve,
              argument_lines=_full_argument_lines)
    return execution_lines(**kw) if cache is None else cache.render(**kw)


def sample_buffer(n=30):
    buffer = SubagentBuffer(index=0, prompt="Investigate the repository", label="SCOUT")
    for i in range(n):
        if i % 3 == 0:
            buffer.response_history[i] = f"Previous response {i} " * 8
        buffer.tool_events.append(ToolEvent(tool_name="shell", command=f"echo {i}",
            status="done", iteration=i, full_output=f"output {i}\n" * 12,
            output=f"output {i}", elapsed=i / 10))
    buffer.iteration = n
    buffer.status = "streaming"
    return buffer


def text_signature(lines):
    return [(line.plain, tuple((span.start, span.end, span.style) for span in line.spans))
            for line in lines]


@pytest.mark.parametrize("full", [False, True])
def test_completed_iterations_survive_stream_updates(full, bound_ui):
    buffer = sample_buffer()
    cache = ExecutionLineCache()
    assert text_signature(rendered(buffer, full=full, cache=cache)) == text_signature(rendered(buffer, full=full))
    stable = cache._sections[4][1]

    buffer.on_chunk("The model is currently generating text")
    assert text_signature(rendered(buffer, full=full, cache=cache)) == text_signature(rendered(buffer, full=full))
    assert cache._sections[4][1] is stable
    assert rendered(buffer, full=full, cache=cache) is cache._lines

    buffer.on_tool_start(tool_name="shell", command="echo new", args={"command": "echo new"})
    assert text_signature(rendered(buffer, full=full, cache=cache)) == text_signature(rendered(buffer, full=full))
    buffer.on_tool_done(output="a new output")
    assert text_signature(rendered(buffer, full=full, cache=cache)) == text_signature(rendered(buffer, full=full))
    buffer.on_iteration(buffer.iteration + 1)
    assert text_signature(rendered(buffer, full=full, cache=cache)) == text_signature(rendered(buffer, full=full))
    assert cache._sections[4][1] is stable


def test_log_cache_invalidates_on_width_and_theme_change(bound_ui):
    buffer = sample_buffer(12)
    cache = ExecutionLineCache()
    first = rendered(buffer, cache=cache)
    assert rendered(buffer, cache=cache) is first
    assert rendered(buffer, width=70, cache=cache) is not first
    before_theme = cache._lines
    bound_ui.set_value(key="colors.fg_primary", value="#123456")
    assert rendered(buffer, width=70, cache=cache) is not before_theme
    assert text_signature(cache._lines) == text_signature(rendered(buffer, width=70))


def test_tasks_reuses_selected_archive_and_layout(bound_ui):
    buffer = sample_buffer(18)
    source = [buffer.to_dict(), sample_buffer(3).to_dict()]
    calls = []
    def build(*, buffer, width, full):
        calls.append((buffer.index, width))
        return rendered(buffer, width=width, full=full)

    overlay = TasksOverlay(session=SimpleNamespace(subagent_runs=[{"name": "test", "buffers": source}]), render_execution=build)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 22)
    overlay.render(90)
    assert len(calls) == 1
    cached = overlay._buffer
    overlay.handle_key("pagedown", None)
    overlay.render(90)
    assert len(calls) == 1
    assert overlay._buffer is cached
    overlay.render(100)
    assert len(calls) == 2
    overlay.handle_key("down", None)
    overlay.render(90)
    assert len(calls) == 3
    assert overlay._buffer is not cached


def test_archived_workers_load_only_selected_payload_and_release_on_close(bound_ui, tmp_path):
    """Load one worker at a time and release its view immediately on navigation"""
    service = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    session = service.create()
    session.add_user_message(content="work")
    workers = [sample_buffer(n=3), sample_buffer(n=7)]
    workers[1].index = 1
    session.add_subagent_run(run={"name": "archived", "buffers": [worker.to_dict() for worker in workers]})
    service.save(session=session)
    assert all(isinstance(buffer, ArchivedMapping) for buffer in session.subagent_runs[0]["buffers"])
    overlay = TasksOverlay(session=session, render_execution=rendered)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 22, invalidate=lambda: None)
    overlay.render(width=90)
    assert overlay._buffer.index == 0
    overlay.handle_key(key="down", event=None)
    assert overlay._buffer is None
    assert overlay._lines == []
    overlay.render(width=90)
    assert overlay._buffer.index == 1
    assert len(overlay._buffer.tool_events) == 7
    overlay.handle_key(key="up", event=None)
    overlay.render(width=90)
    assert len(overlay._buffer.tool_events) == 3
    overlay.finish(result=None)
    assert overlay._buffer is None
    assert overlay._lines == []


@pytest.mark.parametrize("background", [False, True])
def test_tasks_matches_compact_live_log(background, bound_ui):
    """Render archived logs like live logs in both loading paths"""
    buffer = sample_buffer(n=3)
    buffer.tool_events.extend([
        ToolEvent(tool_name="read", command="first.py", status="done", iteration=3),
        ToolEvent(tool_name="grep", command="symbol", status="done", iteration=3),
        ToolEvent(tool_name="shell", command="failed command", status="error",
                  iteration=3, output="failure reason", full_output="failure reason"),
    ])
    overlay = TasksOverlay(
        session=SimpleNamespace(subagent_runs=[{"name": "test", "buffers": [buffer.to_dict()]}]),
        render_execution=rendered,
    )
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 22, invalidate=lambda: None)

    async def load():
        """Wait for archive formatting before checking the displayed log"""
        overlay.render(width=90)
        await overlay._prepare_task
        overlay.render(width=90)

    if background:
        asyncio.run(main=load())
    else:
        overlay.render(width=90)

    assert text_signature(lines=overlay._lines) == text_signature(lines=rendered(buffer=buffer, width=84))
    assert any("failure reason" in line.plain for line in overlay._lines)
    assert not any("output 0" in line.plain for line in overlay._lines)


def test_mentor_reuses_old_review_segments(bound_ui):
    buffer = sample_buffer(20)
    view = SimpleNamespace(buffers=[buffer], text="Review", model_label="model", status="checking")
    overlay = MentorOverlay(view)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 22)
    overlay.render(90)
    stable = overlay._log_caches[buffer]._sections[5][1]
    first_lines = overlay._log_caches[buffer]._lines
    overlay.handle_key("pageup", None)
    overlay.render(90)
    assert overlay._log_caches[buffer]._lines is first_lines
    buffer.on_chunk("The revised answer")
    overlay.render(90)
    assert overlay._log_caches[buffer]._sections[5][1] is stable
    assert text_signature(overlay._log_caches[buffer]._lines) == text_signature(rendered(buffer, width=84))
    buffer.on_done("Completed")
    assert overlay.version()[-1] == 0


def test_live_agent_overlay_reuses_body_across_ticks(bound_ui):
    from necli.interfaces.cli.ui.agent.subagent_view import AgentOverlay, SubagentTracker
    buffer = sample_buffer(24)
    tracker = SubagentTracker(buffers=[buffer], name="Work")
    overlay = AgentOverlay(tracker=tracker, buffer=buffer)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 23)
    overlay.render(90)
    cached = overlay._log_cache._lines
    overlay.handle_key("pageup", None)
    overlay.render(90)
    assert overlay._log_cache._lines is cached
    buffer.on_chunk("Still streaming")
    overlay.render(90)
    assert overlay._log_cache._lines is not cached
    assert text_signature(overlay._log_cache._lines) == text_signature(rendered(buffer, width=84))
    buffer.on_done("Finished")
    assert overlay.version()[-1] == 0


def test_background_task_view_only_rebuilds_on_output_revision(monkeypatch, bound_ui):
    from time import monotonic

    from necli.interfaces.cli.ui.agent.background_view import BackgroundTaskOverlay

    started = monotonic() - 20
    job = SimpleNamespace(
        id="job-1", command="python example.py", output="first line\n" * 500,
        revision=1, status="running", started_at=started, finished_at=None,
    )
    overlay = BackgroundTaskOverlay(job=job)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 23)
    rebuilds = []
    original = overlay._lines

    def checked_lines(width):
        rebuilds.append(width)
        return original(width)

    monkeypatch.setattr(overlay, "_lines", checked_lines)
    overlay.render(80)
    overlay.offset = 3
    overlay.follow = False
    overlay.render(80)
    assert rebuilds == [80]
    job.output = "changed output\n"
    job.revision += 1
    overlay.render(80)
    assert rebuilds == [80, 80]
    overlay.render(100)
    assert rebuilds == [80, 80, 100]


@pytest.mark.parametrize("width", [60, 100])
def test_phase_navigation_selects_agents_at_each_width(bound_ui, width):
    first = SubagentBuffer(index=0, prompt="Inspect", label="Scout", phase="Research")
    second = SubagentBuffer(index=1, prompt="Build", label="Builder", phase="Build")
    tracker = SubagentTracker(buffers=[first, second], name="Run", phased=True)
    overlay = SwarmOverlay(tracker=tracker)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 25)
    console = Console(width=width)

    with console.capture() as captured:
        console.print(overlay.render(width=width))

    output = captured.get()
    assert "Scout" in output
    assert all(len(line) <= width for line in output.splitlines())
    overlay.handle_key(key="left", event=None)
    overlay.handle_key(key="down", event=None)
    overlay.handle_key(key="right", event=None)

    with console.capture() as captured:
        console.print(overlay.render(width=width))

    assert "Builder" in captured.get()
    assert overlay._focus == "agents"


def test_swarm_frame_settings_do_not_leak_or_stale_on_theme_change(bound_ui):
    from necli.interfaces.cli.ui.agent.subagent_view import SubagentTracker, SwarmOverlay
    from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings

    first = SubagentBuffer(index=0, prompt="Inspect", label="Scout", phase="Research")
    second = SubagentBuffer(index=1, prompt="Implement", label="Builder", phase="Research")
    tracker = SubagentTracker(buffers=[first, second], name="Run", phased=True)
    overlay = SwarmOverlay(tracker=tracker)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 25)

    old = overlay.render(100)
    assert current_ui_settings() is bound_ui
    console = Console(width=100)
    with console.capture() as captured:
        console.print(old)
    assert "Scout" in captured.get()
    second.on_start()
    changed = overlay.render(100)
    assert current_ui_settings() is bound_ui
    assert changed is not old

    bound_ui.set_value(key="colors.subagent", value="#123456")
    updated = overlay.render(100)
    assert updated is not changed
    assert current_ui_settings() is bound_ui
