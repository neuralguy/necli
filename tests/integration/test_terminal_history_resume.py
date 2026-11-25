import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from necli.application.sessions.compression import CompressionService
from necli.bootstrap.session import create_session_service
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig
from tests.integration.test_session_history_lazy_loading import CharacterCounter

pytestmark = [pytest.mark.slow, pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")]


@pytest.mark.parametrize("selection", [b"\r", b"3"])
def test_resume_choice_preserves_archive_and_provider_context(tmp_path, selection):
    """Resume through the actual startup menu and send the complete active model context"""
    import pty
    import termios

    rig = TerminalRig(tmp_path=tmp_path, responder=lambda payload: ("continued answer", []))
    service = create_session_service(
        root=rig.home / "sessions", pricing=ModelPricingCatalog(), token_counter=CharacterCounter(),
    )
    saved = service.create(working_dir=str(object=rig.work))
    saved.add_user_message(content="hidden archived question " + "x" * 1_000_000)
    CompressionService(session=saved).compress_reset(compressed_text="preserved compression summary")
    saved.add_user_message(content="retained active question")
    saved.add_assistant_message(content="retained active answer")
    service.save(session=saved)
    directory = service.location(session=saved)
    history = directory / "history.json"
    original = history.read_bytes()
    config = json.loads(s=(rig.home / "config.json").read_text(encoding="utf-8"))
    config["language"] = "en"
    (rig.home / "config.json").write_text(data=json.dumps(obj=config), encoding="utf-8")
    rig.master, slave = pty.openpty()
    root = Path(__file__).resolve().parents[2]
    environment = dict(os.environ)
    environment.update(
        NECLI_HOME=str(object=rig.home), NECLI_LOG_DIR=str(object=rig.home / "logs"),
        PYTHONPATH=str(object=root / "src"), TERM="xterm-256color", NO_COLOR="1",
        COLUMNS="120", LINES="40",
    )
    rig.process = subprocess.Popen(
        args=[sys.executable, "-m", "necli", "cli", "--api", "mock", "--workdir", str(object=rig.work), "--resume", saved.id],
        cwd=rig.work, env=environment, stdin=slave, stdout=slave, stderr=slave,
        start_new_session=True,
    )
    os.close(fd=slave)

    try:
        rig.until(predicate=lambda: not termios.tcgetattr(rig.master)[3] & termios.ICANON, timeout=40)
        assert history.read_bytes() == original
        assert rig.requests == []
        os.write(rig.master, selection)
        rig.until(predicate=lambda: b"\x1b[?2004h" in rig.output, timeout=40)
        rig.send(text="continue restored context")
        rig.until(predicate=lambda: len(rig.requests) == 1, timeout=40)
        request = rig.requests[0]
        contents = [message["content"] for message in request["messages"]]
        assert contents[-3:] == ["retained active question", "retained active answer", "continue restored context"]
        assert any("preserved compression summary" in content for content in contents)
        assert not any("hidden archived question" in content for content in contents)
        assert history.read_bytes() == original
    finally:
        rig.close()
