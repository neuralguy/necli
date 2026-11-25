from types import SimpleNamespace

from prompt_toolkit.buffer import Buffer

from necli.interfaces.cli.ui.buffer_editing import _default_buffer_key
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.rows import RowGroup


def test_minimal_shell_host_supports_editing_and_overlay_redraw():
    redraws = []
    host = SimpleNamespace(
        input_buffer=Buffer(), overlay_buffer=Buffer(), invalidate=lambda: redraws.append(True)
    )
    overlay = Overlay()
    overlay.shell = host
    overlay.text = "abc"
    assert overlay.text == "abc"
    host.overlay_buffer.cursor_position = len(host.overlay_buffer.text)
    overlay.edit_text_key("backspace")
    assert overlay.text == "ab"
    overlay.invalidate()
    assert redraws == [True]
    host.input_buffer.insert_text("hello")
    _default_buffer_key(host, "left", None)
    assert host.input_buffer.cursor_position == 4
    row = RowGroup(label_fn=lambda: "x", open_fn=lambda: None)
    row.shell = host
    assert row.shell is host

