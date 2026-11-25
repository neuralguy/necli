"""UI performance audit: preserve correctness when reusing cached presentation."""
from __future__ import annotations

from collections import deque
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from pytest import MonkeyPatch

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.commands.menus.stats import StatsOverlay
from necli.interfaces.cli.ui.agent.subagent_view import _wrap_preserve
from necli.interfaces.cli.ui.completer import FileAtCompleter
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.shared.localization import Localization


def make_settings(tmp_path):
    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    owner = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    ui = UiDependencies(localization=Localization(settings=owner), settings=owner, display=SimpleNamespace())
    return owner, ui


def test_card_menu_selection_counter_tracks_filter_and_checked_identity(tmp_path):
    owner, ui = make_settings(tmp_path)
    shell = SimpleNamespace(overlay_budget=lambda: 26, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    items = [dict(label=f"Model {i}", hint="Vendor") for i in range(120)]
    with use_ui_settings(settings=owner):
        menu = CardMenu(items=items, shell=shell, ui=ui, title="Choices", multi=True)
        menu.checked = {2, 4}
        version1 = menu.version()
        menu.checked = {1, 5}
        assert menu.version() != version1  # same count, different choices
        menu.selected = 25
        body = menu.render(100)
        assert "26/120" in body
        menu.on_text_changed("Model 11")
        assert len(menu.items) == 11  # 11, 110..119
        assert "1/11" in menu.render(100)
        menu.on_text_changed("")
        assert len(menu.items) == 120
        assert "1/120" in menu.render(100)


def test_stats_internal_cache_refreshes_for_theme_and_budget(tmp_path):
    owner, _ui = make_settings(tmp_path)
    obj = StatsOverlay.__new__(StatsOverlay)
    Overlay.__init__(obj)
    obj.section = 0
    obj.sel = {"session": 0}
    obj.period = None
    obj._cache_key = None
    obj._cache_text = ""
    height = {"rows": 30}
    obj.shell = SimpleNamespace(overlay_budget=lambda: height["rows"])
    calls = []
    def body(*, width):
        calls.append(width)
        return str(owner.get(key="colors.accent"))
    obj._render = body
    with use_ui_settings(settings=owner):
        before = obj.render(100)
        assert obj.render(100) == before and len(calls) == 1
        owner.set_value(key="colors.accent", value="#abcdef")
        assert obj.render(100) == "#abcdef"
        assert len(calls) == 2
        height["rows"] = 20
        obj.render(100)
        assert len(calls) == 3


def test_shell_overlay_cache_includes_theme_revision(tmp_path):
    owner, _ui = make_settings(tmp_path)
    class Screen(Overlay):
        def __init__(self):
            super().__init__()
            self.calls = 0
        def render(self, width):
            self.calls += 1
            return str(owner.get(key="colors.accent"))
        def version(self):
            return 42
    screen = Screen()
    shell = SimpleNamespace(overlay=screen, _width=lambda: 80, overlay_budget=lambda: 18,
        _frame_id=lambda: 5, _ovl_cache=None, ui=SimpleNamespace(settings=owner))
    with use_ui_settings(settings=owner):
        result = ShellLayoutMixin._overlay_ansi(shell)
        assert ShellLayoutMixin._overlay_ansi(shell) == result
        assert screen.calls == 1
        owner.set_value(key="colors.accent", value="#abcdef")
        assert ShellLayoutMixin._overlay_ansi(shell) == "#abcdef"
        assert screen.calls == 2


def test_file_completer_filters_before_result_limit(tmp_path):
    owner, ui = make_settings(tmp_path)
    for i in range(2200):
        (tmp_path / f"{i:04d}_log.txt").touch()
    completer = FileAtCompleter(working_dir=str(tmp_path), ui=ui)
    with use_ui_settings(settings=owner):
        for query, expected in (("@2199", "2199_log.txt"), ("@2100", "2100_log.txt"), ("@0000", "0000_log.txt")):
            suggestions = list(completer.get_completions(Document(query), CompleteEvent()))
            assert expected in [s.text for s in suggestions]
        assert not list(completer.get_completions(Document("@xxxx"), CompleteEvent()))


def test_static_queue_preserves_all_writes_beyond_old_limit(monkeypatch: MonkeyPatch):
    import necli.interfaces.cli.ui.shell_output as output
    shell = ShellOutputMixin()
    shell.app = object()
    shell._loop = None
    shell.overlay = object()
    shell._static_queue = deque()
    shell._static_flush_pending = False
    monkeypatch.setattr(output, "get_app_or_none", lambda: object())
    delivered = []
    for i in range(525):
        shell._emit_static(write=lambda i=i: delivered.append(i))
    assert len(shell._static_queue) == 525
    assert delivered == []
    shell._drain_static()
    assert delivered == list(range(525))


def test_compact_tool_output_wrap_keeps_unicode_and_long_lines():
    import textwrap
    for sample in ("short line", "x " * 50, "😀 test", "строка тест", "", "a\nb", "line with spaces"):
        width = 12
        expected = []
        for line in sample.splitlines() or [""]:
            if line:
                expected.extend(textwrap.wrap(line, width=width, break_long_words=True) or [""])
            else:
                expected.append("")
        assert _wrap_preserve(sample, width) == expected


async def _wait_for_prepared(overlay):
    task = overlay._prepare_task
    assert task is not None
    await task


@pytest.mark.asyncio
async def test_tasks_archive_prepare_does_not_block_render_and_refreshes(tmp_path):
    import threading
    import time

    from rich.text import Text

    from necli.interfaces.cli.ui.agent.subagent_overlays import TasksOverlay
    from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer

    owner, _ = make_settings(tmp_path)
    original = SubagentBuffer(index=0, prompt="Task", label="Agent")
    thread_ids = []
    current = threading.get_ident()
    def build(*, buffer, width, full):
        thread_ids.append(threading.get_ident())
        time.sleep(.07)
        return [Text("Worker result")]
    ov = TasksOverlay(session=SimpleNamespace(subagent_runs=[{"name":"Run", "buffers":[original.to_dict()]}]), render_execution=build)
    ov.shell = SimpleNamespace(overlay_budget=lambda: 28, invalidate=lambda: None)
    with use_ui_settings(settings=owner):
        # Theme bootstrapping is separate from the expensive archive operation.
        owner.appearance_revision()
        start=time.perf_counter()
        ov.render(100)
        assert (time.perf_counter()-start) < .06
        assert ov._prepare_task is not None
        await _wait_for_prepared(ov)
        assert ov._load_revision == 1
        assert [line.plain for line in ov._lines] == ["Worker result"]
        assert thread_ids and all(i != current for i in thread_ids)
        ov.render(100)
        assert len(thread_ids) == 1
        ov.render(85)
        await _wait_for_prepared(ov)
        assert len(thread_ids) == 2


@pytest.mark.asyncio
async def test_tasks_archive_old_preparation_cannot_replace_new_agent(tmp_path):
    import asyncio

    from rich.text import Text

    from necli.interfaces.cli.ui.agent.subagent_overlays import TasksOverlay
    from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer

    owner, _ = make_settings(tmp_path)
    a = SubagentBuffer(index=0, prompt="One", label="One").to_dict()
    b = SubagentBuffer(index=1, prompt="Two", label="Two").to_dict()
    def build(*, buffer, width, full):
        return [Text(buffer.label)]
    ov = TasksOverlay(session=SimpleNamespace(subagent_runs=[{"name":"Run", "buffers":[a,b]}]), render_execution=build)
    ov.shell = SimpleNamespace(overlay_budget=lambda: 28, invalidate=lambda: None)
    with use_ui_settings(settings=owner):
        ov.render(90)
        previous=ov._prepare_task
        ov.handle_key("down", None)
        ov.render(90)
        assert previous is not ov._prepare_task
        with pytest.raises(asyncio.CancelledError):
            await previous
        await _wait_for_prepared(ov)
        assert [line.plain for line in ov._lines] == ["Two"]
        ov.render(90)
        ov.finish(None)
