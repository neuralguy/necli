"""Git screen must not block terminal redraws on repository I/O or diff highlighting."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.text import Text

from necli.core.models.git import GitCommit, GitFile, GitSnapshot, LineStats
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import git as menu
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.shell_keys import ShellKeyBindings


@pytest.fixture
def ui(tmp_path):
    settings = UiSettingsAdapter(
        general=SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None),
        file=tmp_path / "ui.toml",
    )
    with use_ui_settings(settings=settings):
        yield settings


class Repo:
    def __init__(self, pages=None, delay=0):
        self.pages = pages or ["diff --git a/src/a.py b/src/a.py\n@@ -1 +1 @@\n-old\n+new\n"]
        self.delay = delay
        self.calls = []

    def file_diff(self, *, workdir, file, offset):
        self.calls.append((file.path, offset, threading.get_ident()))
        if self.delay:
            time.sleep(self.delay)
        return self.pages[min(len(self.calls) - 1, len(self.pages) - 1)]


def overlay(repo=None, n=1):
    repo = repo or Repo()
    snapshot = GitSnapshot(
        root=".",
        branch="dev",
        files=[GitFile(f"src/folder_{i//20}/file_{i}.py", stats=LineStats(added=2)) for i in range(n)],
    )
    view = menu.GitOverlay(snapshot=snapshot, commits=[], git=repo, diagnostics=Mock())
    view.shell = SimpleNamespace(overlay_budget=lambda: 24, invalidate=Mock(), overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    return view


@pytest.mark.parametrize("width", [60, 110])
@pytest.mark.parametrize("historical", [False, True])
def test_tree_toggle_expands_diff_and_preserves_selection(monkeypatch, ui, width, historical):
    """Toggle the file pane without losing selection or cached frame updates"""
    view = overlay(n=2)
    view.file_index = len(view._visible_rows()) - 1
    path = view._row_file(node=view._current_node()).path
    view.diffs = {path: "selected file diff"}

    if historical:
        view.commit = GitCommit(sha="abc123", short_sha="abc123", date="", subject="change")

    render_diff = Mock(return_value=["selected file diff"])
    monkeypatch.setattr(menu, "_render_diff", render_diff)
    initial_frame = view.render(width=width)
    initial_version = view.version()
    selection = view.selected_paths.copy()
    assert view.handle_key(key="c-b", event=None)
    assert not view.tree_visible
    assert view.focus == "diff"
    assert view.version() != initial_version
    assert "selected file diff" in view.render(width=width)
    assert render_diff.call_args.kwargs["width"] == width - 2

    view.handle_key(key="left", event=None)
    assert view.focus == "diff"
    view.handle_key(key="tab", event=None)

    if not historical:
        assert view.focus == "header"
        view.handle_key(key="tab", event=None)

    assert view.focus == "diff"
    assert view.handle_key(key="c-b", event=None)
    assert view.tree_visible
    assert view.focus == "files"
    assert view._row_file(node=view._current_node()).path == path
    assert view.selected_paths == selection
    assert view.render(width=width) == initial_frame


@pytest.mark.parametrize("focus", ["header", "message"])
def test_tree_toggle_preserves_action_and_message_focus(ui, focus):
    """Keep header navigation and commit input active while toggling the tree"""
    view = overlay()
    view.focus = focus
    view.wants_text = focus == "message"
    view.shell.overlay_buffer.text = "commit message"
    view.handle_key(key="c-b", event=None)
    assert view.focus == focus
    assert view.text == "commit message"
    assert view.wants_text == (focus == "message")
    view.handle_key(key="tab", event=None)
    assert view.focus == "diff"
    assert not view.wants_text


@pytest.mark.asyncio
async def test_terminal_ctrl_b_reaches_git_tree_toggle(ui):
    """Dispatch terminal control bytes through the shell keyboard bindings"""
    view = overlay()
    states = []

    with create_pipe_input() as pipe:
        def invalidate():
            """Record pane state and deliver the next terminal shortcut"""
            states.append((view.tree_visible, view.focus))

            if len(states) == 1:
                pipe.send_bytes(data=b"\x02")
            else:
                app.exit()

        shell = SimpleNamespace(overlay=view, invalidate=invalidate)
        ShellKeyBindings(shell=shell).build()
        app = Application(key_bindings=shell.kb, input=pipe, output=DummyOutput())
        await app.run_async(pre_run=lambda: pipe.send_bytes(data=b"\x02"))

    assert states == [(False, "diff"), (True, "files")]


@pytest.mark.asyncio
async def test_fetch_and_highlight_do_not_block_terminal_loop(monkeypatch, ui):
    repo = Repo(delay=.17)
    view = overlay(repo, n=80)
    main_thread = threading.get_ident()
    highlighter_threads = []
    def slow_highlight(*, raw, path, bridge, width, diagnostics):
        highlighter_threads.append(threading.get_ident())
        time.sleep(.17)
        return ["PREPARED DIFF"]
    monkeypatch.setattr(menu, "_render_diff", slow_highlight)

    # Exclude one-time theme initialization; measure the worktree itself.
    view.mode = "commits"
    view.render(110)
    view.mode = "main"
    start = time.perf_counter()
    first = view.render(110)
    assert (time.perf_counter() - start) < .15
    assert menu.tr(key="git.diff_loading") in first
    assert view._diff_task is not None
    task = view._diff_task
    await task
    assert view._diff_task is None
    assert repo.calls[0][2] != main_thread
    assert highlighter_threads == [repo.calls[0][2]] or all(t != main_thread for t in highlighter_threads)
    assert "PREPARED DIFF" in view.render(110)
    assert len(repo.calls) == 1
    assert view.shell.invalidate.called
    assert view._diff_revision == 1

    for _ in range(5):
        view.render(110)
    assert len(repo.calls) == 1  # the final short page was already complete


@pytest.mark.asyncio
async def test_preview_selection_switch_discards_stale_task(monkeypatch, ui):
    repo = Repo(delay=.05)
    view = overlay(repo, n=2)
    monkeypatch.setattr(menu, "_render_diff", lambda *, path, **kw: [path])
    view.render(110)
    previous_task = view._diff_task
    view.file_index = 3  # next file, not the same file through a parent folder
    view.render(110)
    assert view._diff_task is not previous_task
    await view._diff_task
    assert view._diff_task is None
    assert view._diff_cache
    assert view._current_node().path in view.render(110)


@pytest.mark.asyncio
async def test_diff_cache_changes_with_width_theme_and_paging(monkeypatch, ui):
    # A full first page must fetch the next page once, without doing I/O on redraw.
    page = "diff --git a/x b/x\n@@ -1 +1 @@\n" + "+word\n" * 498
    repo = Repo(pages=[page, "+tail\n"])
    view = overlay(repo)
    calls = []
    def render(*, raw, path, bridge, width, diagnostics):
        calls.append((width, raw))
        return ["line"] * max(20, len(raw.splitlines()))
    monkeypatch.setattr(menu, "_render_diff", render)

    view.render(110)
    await view._diff_task
    assert len(repo.calls) == 1
    assert len(calls) == 1
    view.render(110)
    assert len(calls) == 1
    view.diff_top = 10**9
    view.render(110)
    assert view._diff_task is not None
    await view._diff_task
    assert len(repo.calls) == 2
    assert repo.calls[1][1] == 500
    for _ in range(4):
        view.render(110)
    assert len(repo.calls) == 2

    view.render(90)
    await view._diff_task
    assert len(repo.calls) == 2
    assert calls[-1][0] != calls[-2][0]
    ui.set_value(key="colors.fg_primary", value="#123456")
    view.render(90)
    await view._diff_task
    assert len(repo.calls) == 2
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_git_screen_refreshes_diff_when_ui_layout_changes(ui):
    """Apply the shared layout setting without fetching repository content again"""
    ui.set_value(key="diff.mode", value="inline")
    repo = Repo()
    view = overlay(repo=repo)
    view.tree_visible = False
    view.focus = "diff"
    view.render(width=110)
    await view._diff_task
    inline = Text.from_ansi(text=view.render(width=110)).plain.splitlines()
    assert next(i for i, row in enumerate(inline) if "old" in row) != next(
        i for i, row in enumerate(inline) if "new" in row
    )
    ui.set_value(key="diff.mode", value="side_by_side")
    view.render(width=110)
    await view._diff_task
    paired = Text.from_ansi(text=view.render(width=110)).plain.splitlines()
    assert next(i for i, row in enumerate(paired) if "old" in row) == next(
        i for i, row in enumerate(paired) if "new" in row
    )
    assert len(repo.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [60, 110])
@pytest.mark.parametrize("update", ["page", "appearance"])
async def test_diff_refresh_preserves_scroll_position(monkeypatch, ui, width, update):
    page = "diff --git a/x b/x\n@@ -1 +1 @@\n" + "+word\n" * 498
    repo = Repo(pages=[page, "+tail\n"])
    view = overlay(repo)
    view.focus = "diff"
    monkeypatch.setattr(
        menu, "_render_diff",
        lambda *, raw, **kwargs: [f"ROW {i}" for i in range(len(raw.splitlines()))],
    )
    view.render(width)
    await view._diff_task
    view.diff_top = 100
    view.render(width)
    assert view.diff_top == 100

    if update == "page":
        view._record_diff_page(file=view.snapshot.files[0], page=page)
        view._diff_revision += 1
    else:
        ui.set_value(key="colors.fg_primary", value="#123456")

    loading = view.render(width)
    assert menu.tr(key="git.diff_loading") in loading
    assert view.diff_top == 100
    view.render(width)
    assert view.diff_top == 100
    await view._diff_task
    assert "ROW 100" in view.render(width)
    assert view.diff_top == 100
    assert len(repo.calls) == 1

    view.diff_top = 10**9
    view.render(width)
    await view._diff_task
    view.render(width)
    expected_lines = 1000 if update == "page" else 500
    assert view.diff_top == expected_lines - view._body_rows
    assert len(repo.calls) == 2


def test_visible_rows_and_selection_cache_invalidate(ui):
    view = overlay(n=1400)
    initial = view._visible_rows()
    assert initial is view._visible_rows()
    view.file_index = 0
    view.handle_key("space", None)
    collapsed = view._visible_rows()
    assert collapsed is not initial
    assert len(collapsed) < len(initial)
    view.handle_key("space", None)
    assert len(view._visible_rows()) == len(initial)
    total = view._selected_stats()
    assert total.added == 2800
    view.file_index = 2  # the first file beneath src/folder_0
    view.handle_key("enter", None)
    assert view._selected_stats().added == 2798
    assert view._checked_counts_revision in (-1, view._selection_revision)
    view.render(110)
    assert view._checked_counts_revision == view._selection_revision

@pytest.mark.asyncio
async def test_real_diff_highlight_runs_in_background(ui):
    repo = Repo()
    view = overlay(repo)
    first = view.render(110)
    assert menu.tr(key="git.diff_loading") in first
    task = view._diff_task
    await task
    assert view.error == ""
    assert "+" in view.render(110)
    assert view._diff_task is None


@pytest.mark.asyncio
async def test_git_errors_are_reported_without_retrying(ui):
    from necli.core.models.git import GitError

    repo = Mock()
    repo.file_diff.side_effect = GitError("Test Git failure")
    view = overlay(repo)
    view.render(110)
    await view._diff_task
    assert view.error == "Test Git failure"
    assert view._diff_task is None
    assert view._diff_complete == {view.snapshot.files[0].path}
    view.render(110)
    assert repo.file_diff.call_count == 1
    view.diagnostics.record.assert_called_once()


@pytest.mark.asyncio
async def test_closing_git_overlay_cancels_preview(ui):
    import asyncio

    view = overlay(Repo(delay=.12))
    view.render(110)
    task = view._diff_task
    assert task is not None
    view.finish(None)
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_empty_historical_diff_never_schedules_repeated_work(ui):
    view = overlay(Repo())
    view.diffs = {view.snapshot.files[0].path: ""}
    for _ in range(4):
        rendered = view.render(110)
        assert menu.tr(key="git.diff_empty") in rendered
    assert view._diff_task is None
    assert view._diff_revision == 0


def test_commit_message_typing_reuses_static_git_chrome(monkeypatch, ui):
    """Typing or moving the caret must never revisit the tree, diff, or header."""
    view = overlay(n=600)
    view.diffs = {file.path: "" for file in view.snapshot.files}
    view.focus = "message"
    header = Mock(wraps=view._header)
    body = Mock(wraps=view._main_body)
    monkeypatch.setattr(view, "_header", header)
    monkeypatch.setattr(view, "_main_body", body)

    original = view.render(110)
    assert header.call_count == body.call_count == 1
    frame = view._static_frame
    assert frame is not None

    expected_count = 1
    for text, cursor in (("A", 1), ("Add fix", 7), ("Add fix", 2), ("", 0), ("Fix tests", 9)):
        view.shell.overlay_buffer.text = text
        view.shell.overlay_buffer.cursor_position = cursor
        current = view.render(110)
        assert header.call_count == body.call_count == expected_count
        assert view._static_frame is frame
        assert current != original if text else current == original
        view._static_frame = None
        view.render(110)
        expected_count += 1
        frame = view._static_frame
    assert frame is not None


def test_commit_message_static_cache_tracks_state_changes(monkeypatch, ui):
    """Never reuse file/diff chrome after a meaningful Git or layout change."""
    view = overlay(n=60)
    view.diffs = {file.path: "" for file in view.snapshot.files}
    view.focus = "message"
    view.shell.overlay_buffer.text = "Fix"
    view.shell.overlay_buffer.cursor_position = 3
    body = Mock(wraps=view._main_body)
    monkeypatch.setattr(view, "_main_body", body)

    def verify_invalidation():
        previous = body.call_count
        rendered = view.render(110)
        assert body.call_count == previous + 1
        cached = view._static_frame
        assert view.render(110) == rendered
        assert body.call_count == previous + 1
        assert view._static_frame is cached

    verify_invalidation()
    view.shell.overlay_buffer.text = "Fix more"
    view.shell.overlay_buffer.cursor_position = 3
    view.render(110)
    assert body.call_count == 1

    view.file_index = 3
    verify_invalidation()
    view.diff_top = 1
    verify_invalidation()
    view.collapsed.add("src/folder_0")
    verify_invalidation()
    view._toggle_row_selection()
    verify_invalidation()
    view.action = 1
    verify_invalidation()
    view.focus = "files"
    verify_invalidation()
    view.focus = "message"
    verify_invalidation()
    view.error = "Problem"
    verify_invalidation()
    view.error = ""
    view.notice = "Updated"
    verify_invalidation()
    view._diff_revision += 1
    verify_invalidation()

    view.render(90)
    assert body.call_count == 12
    ui.set_value(key="colors.fg_primary", value="#123456")
    verify_invalidation()

    view.shell.overlay_budget = lambda: 20
    verify_invalidation()
    view.mode = "commits"
    view.render(110)
    assert "Updated" in view.render(110)


@pytest.mark.asyncio
async def test_commit_message_updates_when_background_diff_finishes(ui):
    repo = Repo(delay=.07)
    view = overlay(repo, n=20)
    view.focus = "message"
    view.shell.overlay_buffer.text = "Commit message"
    view.shell.overlay_buffer.cursor_position = len(view.shell.overlay_buffer.text)

    first = view.render(110)
    assert menu.tr(key="git.diff_loading") in first
    view.shell.overlay_buffer.text = "Commit message continued"
    view.shell.overlay_buffer.cursor_position = len(view.shell.overlay_buffer.text)
    assert menu.tr(key="git.diff_loading") in view.render(110)
    await view._diff_task
    assert menu.tr(key="git.diff_loading") not in view.render(110)
    assert "Commit message continued" in view.render(110)
    assert len(repo.calls) == 1
