from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.buffer import Buffer
from rich.text import Text

from necli.core.models.git import GitCommit, GitError, GitFile, GitSnapshot
from necli.infrastructure.git import GitRepository as GitAdapter
from necli.interfaces.cli.commands import slash
from necli.interfaces.cli.commands.menus import git as menu
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin


@pytest.mark.parametrize("subject", ["last", "long subject " * 30])
def test_commit_browser_preserves_metadata_when_subject_is_clipped(bound_ui_settings, subject):
    """Keep commit metadata and safe repository text in clipped history rows"""
    overlay = menu.GitOverlay(
        snapshot=GitSnapshot(root=".", branch="main", files=[]),
        commits=[
            GitCommit(
                sha="deadbeef",
                short_sha="deadbeef",
                date="2026-11-16",
                subject=subject,
                author="Alice\x1b",
            ),
            GitCommit(
                sha="cafebabe",
                short_sha="cafebabe",
                date="2026-11-15",
                subject="previous",
                author="Bob",
            ),
        ],
        git=Mock(),
        diagnostics=Mock(),
    )
    lines = overlay._commits_body(width=80, budget=6)
    selected = Text.from_ansi(text=lines[0]).plain.rstrip()

    cursor = bound_ui_settings.get(key="menu_icons.cursor")
    metadata, rendered_subject = selected.rsplit(sep="  ", maxsplit=1)
    assert metadata == f" {cursor} deadbeef  2026-11-16  Alice␛"

    if subject == "last":
        assert rendered_subject == subject

    assert Text.from_ansi(text=lines[1]).plain == "   cafebabe  2026-11-15  Bob  previous"


class Sink:
    def __init__(self):
        self.events = []

    def record(self, **event):
        self.events.append(event)


class Repo:
    def __init__(self, root):
        self.root = root
        self.seen = []

    def load_snapshot(self, *, workdir):
        self.seen.append(("snapshot", workdir))
        return GitSnapshot(root=self.root, branch="main", files=[GitFile("change.txt")])

    def list_commits(self, *, workdir):
        self.seen.append(("commits", workdir))
        return [GitCommit(sha="deadbeef", short_sha="deadbeef", date="", subject="last")]

    def reset_to_commit(self, *, workdir, sha, mode):
        self.seen.append(("reset", workdir, sha, mode))
        return sha


class Shell:
    def __init__(self, actions):
        self.ui = object()
        self.actions = iter(actions)
        self.overlays = []

    async def run_overlay(self, *, overlay):
        self.overlays.append(overlay)
        return next(self.actions)


@pytest.mark.asyncio
async def test_slash_git_routes_explicit_repo_shell_diagnostics(monkeypatch):
    captured = []

    async def run_menu(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(
        "necli.interfaces.cli.commands.definitions.interactive.git_interactive", run_menu
    )
    first_repo, second_repo = object(), object()
    first_sink, second_sink = Sink(), Sink()
    first_shell, second_shell = Shell([]), Shell([])

    async def invoke(repo, sink, shell, path):
        services = SimpleNamespace(
            git=repo, diagnostics=sink, tools=object(), integrations=object()
        )
        result = await slash._handle_slash(
            cmd="/git",
            model="test",
            session=SimpleNamespace(working_dir=path),
            skills=object(),
            services=services,
            shell=shell,
        )
        assert not result.do_new

    await asyncio.gather(
        invoke(first_repo, first_sink, first_shell, "/first"),
        invoke(second_repo, second_sink, second_shell, "/second"),
    )
    assert captured == [
        {"git": first_repo, "workdir": "/first", "shell": first_shell, "diagnostics": first_sink},
        {
            "git": second_repo,
            "workdir": "/second",
            "shell": second_shell,
            "diagnostics": second_sink,
        },
    ]
    assert len(first_sink.events) == len(second_sink.events) == 1


@pytest.mark.asyncio
async def test_git_interactive_uses_supplied_repo_in_each_run():
    first, second = Repo("/first"), Repo("/second")
    first_shell, second_shell = Shell([None]), Shell([None])
    first_sink, second_sink = Sink(), Sink()
    await asyncio.gather(
        menu.git_interactive(
            workdir="/first", git=first, shell=first_shell, diagnostics=first_sink
        ),
        menu.git_interactive(
            workdir="/second", git=second, shell=second_shell, diagnostics=second_sink
        ),
    )
    assert first.seen == [("snapshot", "/first"), ("commits", "/first")]
    assert second.seen == [("snapshot", "/second"), ("commits", "/second")]
    assert first_shell.overlays[0].git is first
    assert second_shell.overlays[0].git is second
    assert first_shell.overlays[0].diagnostics is first_sink
    assert second_shell.overlays[0].diagnostics is second_sink


@pytest.mark.asyncio
async def test_reset_confirmation_uses_run_shell_ui_and_repository(monkeypatch):
    repo = Repo("/project")
    shell = Shell([menu.GitAction(name="reset", sha="deadbeef", reset_mode="hard"), None])
    sink = Sink()
    confirmed = []

    async def confirm(**kwargs):
        confirmed.append(kwargs)
        return True

    monkeypatch.setattr(menu, "confirm", confirm)
    await menu.git_interactive(workdir="/project", git=repo, shell=shell, diagnostics=sink)
    assert confirmed[0]["shell"] is shell
    assert confirmed[0]["ui"] is shell.ui
    assert confirmed[0]["danger"] is True
    assert ("reset", "/project", "deadbeef", "hard") in repo.seen


def test_failed_diff_highlight_falls_back_and_records_diagnostic(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("renderer failed")

    monkeypatch.setattr(menu, "Syntax", broken)
    monkeypatch.setattr(menu, "syntax_theme", lambda: object())
    monkeypatch.setattr(
        menu, "current_ui_settings", lambda: SimpleNamespace(get=lambda *, key: ())
    )
    first = Sink()
    rendered = menu._highlight_code("sample", "python", diagnostics=first)
    assert isinstance(rendered, Text)
    assert rendered.plain == "sample"
    assert len(first.events) == 1
    assert first.events[0]["event_name"] == "cli.git.highlight_failed"
    assert first.events[0]["values"]["error_type"] == "ValueError"


def test_git_overlay_requires_diagnostics_port():
    with pytest.raises(TypeError, match="diagnostics"):
        menu.GitOverlay(snapshot=GitSnapshot(".", "main", []), commits=[], git=Mock())


def test_git_worktree_enter_toggles_selection_and_space_collapses():
    """Keep file selection and directory expansion on their assigned keys"""
    overlay = menu.GitOverlay(
        snapshot=GitSnapshot(
            root=".",
            branch="main",
            files=[GitFile(path="src/first.py"), GitFile(path="src/second.py")],
        ),
        commits=[],
        git=Mock(),
        diagnostics=Sink(),
    )
    overlay.handle_key(key="enter", event=None)
    assert overlay.selected_paths == set()
    assert overlay.collapsed == set()

    overlay.handle_key(key="enter", event=None)
    assert overlay.selected_paths == {"src/first.py", "src/second.py"}

    overlay.handle_key(key="space", event=None)
    assert overlay.collapsed == {"src"}
    assert overlay.selected_paths == {"src/first.py", "src/second.py"}

    overlay.handle_key(key="space", event=None)
    assert overlay.collapsed == set()

    overlay.file_index = 1
    overlay.handle_key(key="enter", event=None)
    assert overlay.selected_paths == {"src/second.py"}

    overlay.handle_key(key="space", event=None)
    assert overlay.collapsed == set()


def test_git_commit_view_space_collapses_without_changing_file_selection():
    """Keep historical commit directories collapsible without toggling files"""
    overlay = menu.GitOverlay(
        snapshot=GitSnapshot(root=".", branch="main", files=[GitFile(path="src/file.py")]),
        commits=[],
        commit=GitCommit(sha="deadbeef", short_sha="deadbeef", date="", subject="last"),
        git=Mock(),
        diagnostics=Sink(),
    )
    overlay.handle_key(key="enter", event=None)
    assert overlay.collapsed == set()

    overlay.handle_key(key="space", event=None)
    assert overlay.collapsed == {"src"}

    overlay.handle_key(key="space", event=None)
    assert overlay.collapsed == set()


def test_composition_binds_real_git_adapter(monkeypatch):
    from necli.bootstrap import container as composition

    monkeypatch.setattr(
        composition, "create_frontend_runtime", lambda **kwargs: (object(), object())
    )
    root = object.__new__(composition.ApplicationContainer)
    root.runtime = SimpleNamespace(diagnostics=Sink(), background=object())
    root.session_service = object()
    frontend = root.frontend_services(
        agent_run=object(),
        providers=object(),
        tools=object(),
        integrations=object(),
        settings=object(),
        invalidate_model_callback=lambda: None,
    )
    assert isinstance(frontend.git, GitAdapter)
    assert frontend.diagnostics is root.runtime.diagnostics


class LiveShell(ShellLayoutMixin):
    """Exercise the real overlay lifecycle without terminal output"""

    def __init__(self):
        """Provide the shell state needed by the overlay lifecycle"""
        self.app = None
        self.overlay = None
        self._overlay_stack = []
        self.overlay_buffer = Buffer()
        self._static_queue = []
        self.invalidate = Mock()


@pytest.mark.parametrize("notice", ["", "Git action complete"])
def test_git_footer_reserves_a_blank_row_before_text(bound_ui_settings, notice):
    """Keep Git footer text visible on the row after its blank separator"""
    shell = LiveShell()
    shell._confirm_exit_until = None
    shell._notice_text = notice
    shell.overlay = menu.GitOverlay(
        snapshot=GitSnapshot(root=".", branch="main", files=[]),
        commits=[],
        git=Mock(),
        diagnostics=Sink(),
    )
    expected = notice or shell.overlay.hint()
    rows = "".join(text for _, text in shell._below_fragments()).splitlines()
    assert rows == ["", f"  {expected}"]
    assert shell._below_height() == len(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("action_name", ["commit", "stash"])
@pytest.mark.parametrize("leave_changes", [False, True])
async def test_git_menu_stays_open_after_worktree_action(tmp_path, action_name, leave_changes):
    """Keep the Git menu open after real operations on clean or dirty worktrees"""
    subprocess.run(args=["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)

    for key, value in (("user.name", "Test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
        subprocess.run(
            args=["git", "-C", str(tmp_path), "config", key, value],
            check=True,
            capture_output=True,
        )

    for name in ("selected.txt", "remaining.txt"):
        (tmp_path / name).write_text(data="initial\n", encoding="utf-8")

    subprocess.run(args=["git", "-C", str(tmp_path), "add", "."], check=True, capture_output=True)
    subprocess.run(
        args=["git", "-C", str(tmp_path), "commit", "-qm", "Initial"],
        check=True,
        capture_output=True,
    )
    (tmp_path / "selected.txt").write_text(data="changed\n", encoding="utf-8")

    if leave_changes:
        (tmp_path / "remaining.txt").write_text(data="remaining\n", encoding="utf-8")

    shell = LiveShell()
    workflow = asyncio.create_task(
        coro=menu.git_interactive(
            workdir=str(tmp_path), git=GitAdapter(), shell=shell, diagnostics=Sink()
        )
    )

    async def exercise():
        """Check that repository operations never detach the active overlay"""
        while shell.overlay is None:
            await asyncio.sleep(delay=0.001)

        overlay = shell.overlay
        future = overlay.future
        assert {file.path for file in overlay.snapshot.files} >= {"selected.txt"}
        overlay.finish(result=menu.GitAction(
            name=action_name,
            files=(GitFile(path="selected.txt"),),
            message="Selected change",
        ))
        task = overlay._action_task
        assert task is not None

        while not task.done():
            assert shell.overlay is overlay
            assert not future.done()
            await asyncio.sleep(delay=0.001)

        await task
        assert shell.overlay is overlay
        assert not future.done()
        assert overlay.error == ""

        if leave_changes:
            assert [file.path for file in overlay.snapshot.files] == ["remaining.txt"]
        else:
            assert overlay.snapshot.files == []

        if action_name == "commit":
            assert overlay.commits[0].subject == "Selected change"

        overlay.finish(result=None)
        await workflow

    await asyncio.wait_for(fut=exercise(), timeout=5)
    assert shell.overlay is None


@pytest.mark.asyncio
async def test_failed_commit_keeps_overlay_and_message_for_retry():
    """Keep the attached screen and commit input after a repository error"""
    repo = Mock()
    repo.commit_files.side_effect = GitError("Commit rejected")
    overlay = menu.GitOverlay(
        snapshot=GitSnapshot(root=".", branch="main", files=[GitFile(path="change.txt")]),
        commits=[],
        git=repo,
        diagnostics=Sink(),
    )
    shell = LiveShell()
    lifecycle = asyncio.create_task(coro=shell.run_overlay(overlay=overlay))
    await asyncio.sleep(delay=0)
    overlay.focus = "message"
    overlay.wants_text = True
    overlay.text = "Retry this message"
    overlay.handle_key(key="enter", event=None)
    task = overlay._action_task
    overlay.handle_key(key="enter", event=None)
    overlay.handle_key(key="escape", event=None)
    assert overlay._action_task is task
    await task
    assert shell.overlay is overlay
    assert not overlay.future.done()
    assert overlay.error == "Commit rejected"
    assert overlay.text == "Retry this message"
    assert overlay.focus == "message"
    assert repo.commit_files.call_count == 1
    overlay.finish(result=None)
    await lifecycle


@pytest.mark.asyncio
async def test_real_git_worktree_opens_in_supplied_terminal(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "new_file.txt").write_text("untracked\n", encoding="utf-8")
    shell = Shell([None])
    sink = Sink()
    await menu.git_interactive(
        workdir=str(tmp_path), git=GitAdapter(), shell=shell, diagnostics=sink
    )
    assert len(shell.overlays) == 1
    assert shell.overlays[0].diagnostics is sink
    assert any(item.path == "new_file.txt" for item in shell.overlays[0].snapshot.files)
