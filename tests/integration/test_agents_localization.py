import sys

import pytest

from necli.interfaces.cli.ui.overlays import strip_ansi
from necli.interfaces.shared.localization import t
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig
from tests.integration.test_checkpoint94_terminal_menu_interrupts import _config, _key, _on_menu


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
@pytest.mark.parametrize(argnames="language", argvalues=["ru", "en"])
def test_agents_system_roles_are_localized_in_terminal(tmp_path, language):
    """Open the real role catalog and its localized system detail panel"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UNUSED", []))

    try:
        rig.start(timeout=60)

        if language == "ru":
            rig.send(text="/lang")
            _on_menu(rig=rig, marker=t(key="lang.subtitle", language="en"))
            _key(rig=rig, text="\x1b[B\r")
            rig.until(predicate=lambda: _config(rig=rig).get("language") == "ru")

        rig.send(text="/agents")
        _on_menu(rig=rig, marker=t(key="presets.system", language=language))
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker=f"{t(key='presets.role_scout', language=language)} (scout)")

        for role in ("scout", "implement", "verify", "merge"):
            rig.until(predicate=lambda role=role: t(key=f"presets.role_{role}", language=language) in strip_ansi(s=rig.output.decode(errors="replace")))

        _on_menu(rig=rig, marker=t(key="presets.model_default", language=language))
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker=t(key="presets.role_scout_description", language=language))
        assert not rig.requests
    finally:
        rig.close()
