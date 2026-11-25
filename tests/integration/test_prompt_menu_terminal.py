import json
import os

import pytest

from necli.interfaces.cli.ui.overlays import strip_ansi
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.parametrize("populated", [True, False])
def test_prompt_panel_preview_and_separated_creation_in_terminal(tmp_path, populated):
    """Show inline instructions and open creation through the actual terminal"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UNUSED", []))

    if populated:
        directory = rig.home / "prompts"
        directory.mkdir()
        (directory / "alpha.md").write_text(data="Check boundaries\nHidden second line", encoding="utf-8")
        (directory / "beta.md").write_text(data="", encoding="utf-8")

    rig.start()

    try:
        rig.send(text="/prompts")
        rig.until(predicate=lambda: b"Create prompt" in rig.output)
        rendered = strip_ansi(s=rig.output.decode(errors="replace"))
        assert "Prompts disabled" not in rendered

        if populated:
            assert any("alpha" in line and "Check boundaries" in line for line in rendered.splitlines())
            assert any("beta" in line and "Prompt is empty" in line for line in rendered.splitlines())
            assert "Hidden second line" not in rendered
            os.write(rig.master, b"\x1b[B\x1b[B")

        os.write(rig.master, b"\x1b[B\r")
        rig.until(predicate=lambda: b"Prompt name" in rig.output)
        os.write(rig.master, b"\x1b")
        assert json.loads(s=(rig.home / "config.json").read_text()).get("user_prompt_enabled") is False
    finally:
        rig.close()
