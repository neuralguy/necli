from __future__ import annotations

import contextlib
import subprocess
from types import SimpleNamespace

import pytest


def test_runtime_supervisor_passes_piped_stdin_and_returns_child_status(monkeypatch):
    """Preserve child status and keep consumed input out of process metadata"""
    from necli.bootstrap import terminal_entry

    captured = {}

    def fake_run(args, *, env, input, check):
        """Capture the child invocation without launching a process"""
        captured.update(args=args, env=env, input=input, check=check)
        return subprocess.CompletedProcess(args=args, returncode=7)

    monkeypatch.setattr(terminal_entry.sys, "platform", "win32")
    monkeypatch.setattr(terminal_entry.subprocess, "run", fake_run)
    monkeypatch.setattr(terminal_entry.sys, "argv", ["necli", "run", "a prompt"])
    with pytest.raises(SystemExit) as exit_error:
        terminal_entry._exec_composed_runtime(piped_input="секретный stdin")

    assert exit_error.value.code == 7
    assert captured["input"] == "секретный stdin".encode()
    assert captured["check"] is False
    assert "секретный stdin" not in repr(captured["env"])
    assert captured["args"][-2:] == ["run", "a prompt"]


def test_windows_supervisor_runs_actual_runtime_with_unicode_input(monkeypatch, tmp_path, capfd):
    """Run the actual child process through the Windows supervision branch"""
    import json
    import sys

    from necli.bootstrap import terminal_entry

    monkeypatch.setenv("NECLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOGURU_AUTOINIT", "0")
    monkeypatch.setattr(terminal_entry, "sys", SimpleNamespace(platform="win32", executable=sys.executable, argv=["entry", "run", "--json", "--api", "несуществующий", "проверка"]))

    with pytest.raises(SystemExit) as error:
        terminal_entry._exec_composed_runtime(piped_input="данные из stdin")

    assert error.value.code == 2
    payload = json.loads(capfd.readouterr().out)
    assert payload == {"ok": False, "error": "API provider not found: несуществующий"}


def test_runtime_supervisor_uses_inherited_stdin_without_replacing_it(monkeypatch):
    """Leave interactive standard input attached to the child"""
    from necli.bootstrap import terminal_entry

    captured = {}
    monkeypatch.setattr(terminal_entry.sys, "platform", "win32")
    monkeypatch.setattr(
        terminal_entry.subprocess,
        "run",
        lambda args, **kwargs: captured.update(args=args, **kwargs)
        or subprocess.CompletedProcess(args=args, returncode=0),
    )
    monkeypatch.setattr(terminal_entry.sys, "argv", ["necli", "cli"])
    with pytest.raises(SystemExit) as exit_error:
        terminal_entry._exec_composed_runtime()

    assert exit_error.value.code == 0
    assert captured["input"] is None


def test_headless_explicit_prompt_skips_idle_windows_pipe(monkeypatch):
    """Avoid reading an idle pipe when a positional prompt is present"""
    from necli.interfaces.headless import command

    class Pipe:
        def isatty(self):
            """Expose redirected input"""
            return False

        def read(self):
            """Fail if the idle pipe is read"""
            raise AssertionError("empty inherited pipe must not be read")

    monkeypatch.setattr(command.sys, "stdin", Pipe())
    monkeypatch.setattr(command.sys, "platform", "win32")
    monkeypatch.setattr(command, "_windows_stdin_ready", lambda: False)
    assert command._read_stdin_if_piped(has_prompt=True) == ""


def test_headless_explicit_prompt_reads_ready_windows_pipe(monkeypatch):
    """Retain ready redirected text alongside a positional prompt"""
    from necli.interfaces.headless import command

    monkeypatch.setattr(command.sys, "stdin", SimpleNamespace(isatty=lambda: False, read=lambda: "привет"))
    monkeypatch.setattr(command.sys, "platform", "win32")
    monkeypatch.setattr(command, "_windows_stdin_ready", lambda: True)
    assert command._read_stdin_if_piped(has_prompt=True) == "привет"


def test_windows_pipe_readiness_uses_pointer_sized_handle(monkeypatch):
    """Probe available bytes through a pointer-safe Windows API signature."""
    from necli.interfaces.headless import command

    class Peek:
        def __call__(self, handle, buffer, size, read, available, remaining):
            """Populate the available-byte output through the native pointer"""
            assert handle == 0x123456789
            available._obj.value = 3
            return 1

    peek = Peek()
    monkeypatch.setattr(command, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: 0x123456789), raising=False)
    monkeypatch.setattr(command.ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(PeekNamedPipe=peek, GetFileType=type("FileType", (), {"__call__": lambda self, handle: 3})())), raising=False)
    monkeypatch.setattr(command.sys, "stdin", SimpleNamespace(fileno=lambda: 0))
    assert command._windows_stdin_ready()
    assert peek.argtypes[0] is command.ctypes.c_void_p


def test_headless_explicit_prompt_accepts_redirected_windows_file(monkeypatch):
    """Treat a redirected disk file as ready rather than an idle pipe"""
    from necli.interfaces.headless import command

    class FileType:
        """Expose the native disk-file type"""

        def __call__(self, handle):
            """Return the Windows disk-handle classification"""
            return 1

    monkeypatch.setattr(command, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: 12), raising=False)
    monkeypatch.setattr(command.ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(GetFileType=FileType())), raising=False)
    monkeypatch.setattr(command.sys, "stdin", SimpleNamespace(fileno=lambda: 0))
    assert command._windows_stdin_ready()


def test_keyreader_normalizes_interrupt(monkeypatch):
    """Normalize console interrupts for navigation and text input"""
    from necli.interfaces.cli.ui import _keyreader

    def interrupted(**kwargs):
        """Raise the interrupt from the platform input boundary"""
        raise KeyboardInterrupt

    monkeypatch.setattr(_keyreader, "_read_key_impl", interrupted)
    assert _keyreader._read_key() == "ctrl-c"
    assert _keyreader._read_key(text_input=True) == "ctrl-c"
    assert _keyreader.drain_keys() == "ctrl-c"
    assert _keyreader.drain_text_keys() == "ctrl-c"


def test_windows_poll_waits_for_timer_without_reading_a_key(monkeypatch):
    """Expire a Windows poll without blocking on key acquisition"""
    from necli.interfaces.cli.ui import poll

    elapsed = {"value": 0.0}

    def monotonic():
        """Advance the simulated monotonic clock"""
        elapsed["value"] += 0.1
        return elapsed["value"]

    from necli.interfaces.cli.ui import _keyreader

    monkeypatch.setattr(_keyreader, "_IS_WIN", True)
    monkeypatch.setattr(_keyreader, "msvcrt", SimpleNamespace(kbhit=lambda: False), raising=False)
    monkeypatch.setattr(poll.time, "monotonic", monotonic)
    sleeps = []
    monkeypatch.setattr(poll.time, "sleep", lambda delay: sleeps.append(delay))
    monkeypatch.setattr(poll.sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: 0))
    monkeypatch.setattr(poll, "raw_mode", contextlib.nullcontext)
    monkeypatch.setattr(poll, "drain_keys", lambda: "unexpected")
    monkeypatch.setattr(poll, "_render_poll", lambda **kwargs: "poll")
    monkeypatch.setattr(poll, "_visual_line_count", lambda **kwargs: 1)
    monkeypatch.setattr(poll, "_get_term_width", lambda: 80)
    monkeypatch.setattr(poll, "_clear_lines", lambda **kwargs: None)

    result = poll._run_poll_step_legacy("question", ["option"])
    assert result == (poll._SKIPPED, True)
    assert sleeps


def test_poll_cancels_interrupt_during_readiness_wait(monkeypatch):
    """Cancel cleanly when Ctrl+C interrupts the timed wait"""
    from necli.interfaces.cli.ui import poll

    def interrupt(**kwargs):
        """Raise the console interrupt during readiness polling"""
        raise KeyboardInterrupt

    monkeypatch.setattr(poll.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(poll, "raw_mode", contextlib.nullcontext)
    monkeypatch.setattr(poll, "wait_for_key", interrupt)
    monkeypatch.setattr(poll, "_render_poll", lambda **kwargs: "question")
    monkeypatch.setattr(poll, "_get_term_width", lambda: 80)
    monkeypatch.setattr(poll, "_clear_lines", lambda **kwargs: None)
    assert poll._run_poll_step_legacy(question="q", options=["a"]) == (poll._CANCELLED, False)


def test_windows_path_completer_accepts_backslash_separator(tmp_path):
    """Complete a nested file reference separated with backslashes"""
    from prompt_toolkit.document import Document

    from necli.interfaces.cli.ui.completer import FileAtCompleter

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "file.txt").touch()
    localizer = SimpleNamespace(t=lambda **kwargs: "file")
    completer = FileAtCompleter(
        working_dir=str(tmp_path), ui=SimpleNamespace(localization=localizer)
    )
    completions = list(completer.get_completions(Document(text="@docs\\fi"), None))
    assert [completion.text for completion in completions] == ["docs/file.txt"]


def test_windows_editor_defaults_to_notepad(monkeypatch):
    """Choose the native editor when no override is configured"""
    from necli.interfaces.cli.commands.menus import _editor

    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.setattr(_editor.os, "name", "nt")
    assert _editor.editor_command() == "notepad"


def test_cli_reconfigures_its_own_streams_as_utf8(monkeypatch):
    """Set UTF-8 before the lightweight command consumes input"""
    from importlib import import_module

    from click.testing import CliRunner

    entry = import_module(name="necli.cli")

    configured = []

    class Stream:
        def reconfigure(self, *, encoding, errors):
            """Record the application stream encoding contract"""
            configured.append((encoding, errors))

    monkeypatch.setattr(entry, "initialize_process", lambda **kwargs: None)
    monkeypatch.setattr(entry, "sys", SimpleNamespace(stdin=Stream(), stdout=Stream(), stderr=Stream()))
    result = CliRunner().invoke(cli=entry.cli, args=["run", "--help"])
    assert result.exit_code == 0
    assert configured == [("utf-8", "replace")] * 3


def test_windows_clipboard_uses_utf8_powershell(monkeypatch):
    """Preserve Unicode clipboard bytes without the OEM code page"""
    from necli.interfaces.cli.ui import clipboard_copy

    captured = {}

    def run(**kwargs):
        """Capture the clipboard process input"""
        captured.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(clipboard_copy, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(clipboard_copy.shutil, "which", lambda cmd: cmd == "powershell.exe")
    monkeypatch.setattr(clipboard_copy.subprocess, "run", run)
    assert clipboard_copy.copy_to_clipboard(text="Текст") is None
    assert captured["args"][0] == "powershell.exe"
    assert captured["input"] == "Текст".encode()


def test_clipboard_clip_fallback_uses_utf16_bom(monkeypatch):
    """Pass Unicode text to clip without depending on the console code page"""
    from necli.interfaces.cli.ui import clipboard_copy

    captured = {}

    def run(**kwargs):
        """Capture the native clipboard process input"""
        captured.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(clipboard_copy.shutil, "which", lambda cmd: cmd == "clip.exe")
    monkeypatch.setattr(clipboard_copy.subprocess, "run", run)
    assert clipboard_copy.copy_to_clipboard(text="Текст") is None
    assert captured["input"] == b"\xff\xfe" + "Текст".encode(encoding="utf-16-le")
