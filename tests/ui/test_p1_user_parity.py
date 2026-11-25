from types import SimpleNamespace

import pytest

from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.cli.ui.text_layout import visible_width


@pytest.mark.parametrize("width", [40, 60, 80, 120])
def test_status_line_reflows_with_terminal_width(width, bound_ui_settings):
    """Keep the current status on a full-width line when terminal size changes"""
    shell = ShellLayoutMixin()
    shell.overlay = None
    shell._width = lambda: width
    shell._recalled_queue_count = 0
    shell._queued_messages = []
    shell._notice_text = ""
    shell._status_text = f"SWARM {width}"
    shell.ui = SimpleNamespace(settings=bound_ui_settings)
    fragments = shell._status_fragments()
    assert f"SWARM {width}" in "".join(text for _, text in fragments)
    assert sum(visible_width(s=text) for _, text in fragments) == width
