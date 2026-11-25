import builtins
import runpy
import sys

from prompt_toolkit.input import DummyInput, create_pipe_input

from necli.interfaces.cli.ui import focus


def test_windows_focus_module_skips_posix_import(monkeypatch):
    """Load focus tracking on Windows without importing the POSIX input module"""
    original_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        """Reject imports of the platform-specific POSIX input module"""

        if name == "prompt_toolkit.input.vt100":
            raise AssertionError("POSIX input imported on Windows")

        return original_import(name=name, globals=globals, locals=locals, fromlist=fromlist, level=level)

    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        patch.setattr(builtins, "__import__", guarded_import)
        module = runpy.run_path(path_name=focus.__file__)
        assert module["wrap_input_for_focus_tracking"](base_input=DummyInput()) is None


def test_non_vt100_input_is_not_wrapped():
    """Leave inputs without a VT100 parser outside focus tracking"""
    assert focus.wrap_input_for_focus_tracking(base_input=DummyInput()) is None


def test_vt100_focus_events_are_removed_from_keyboard_input():
    """Preserve typed characters while consuming terminal focus events"""
    focus.reset_focus_state()

    try:
        with create_pipe_input() as base_input:
            assert focus.wrap_input_for_focus_tracking(base_input=base_input) is base_input
            base_input.send_text(data="a\x1b[Ib")
            assert [key.data for key in base_input.read_keys()] == ["a", "b"]
            assert focus.is_terminal_focused() is True
            base_input.send_text(data="\x1b[Oc")
            assert [key.data for key in base_input.read_keys()] == ["c"]
            assert focus.is_terminal_focused() is False
    finally:
        focus.reset_focus_state()
