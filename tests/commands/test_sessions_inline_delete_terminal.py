import os

import pytest

from necli.bootstrap.session import create_session_service
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.slow
@pytest.mark.integration
def test_delete_keeps_terminal_catalog_open(tmp_path):
    """Delete a saved session without leaving or reentering the alternate screen"""
    rig = TerminalRig(tmp_path, lambda _: ("UNEXPECTED_REQUEST", [])).start(timeout=30)
    service = create_session_service(root=rig.home / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    session = service.create(working_dir=str(rig.work))
    session.add_user_message(content="DELETE_TARGET_INLINE")
    service.save(session=session)
    survivor = service.create(working_dir=str(rig.work))
    survivor.add_user_message(content="KEEP_TARGET_INLINE")
    service.save(session=survivor)
    target = service.location(session=session)

    try:
        rig.send("/sessions")
        rig.until(predicate=lambda: b"DELETE_TARGET_INLINE" in rig.output, timeout=20)
        os.write(rig.master, b"delete_target")
        rig.until(predicate=lambda: b"1/1" in rig.output, timeout=10)
        start = len(rig.output)
        os.write(rig.master, b"\x04")
        rig.until(predicate=lambda: b"Delete?" in rig.output[start:] or "Удалить?".encode() in rig.output[start:], timeout=10)
        assert target.exists()
        start = len(rig.output)
        os.write(rig.master, b"\x04")
        rig.until(predicate=lambda: not target.exists() and b"No" in rig.output[start:] and b"data" in rig.output[start:], timeout=10)
        output = rig.output[start:]
        assert b"\x1b[?1049l" not in output
        assert b"\x1b[?1049h" not in output
        assert b"\x1b[2J" not in output
        assert service.location(session=survivor).exists()
        os.write(rig.master, b"\x03")
        rig.until(predicate=lambda: b"KEEP_TARGET_INLINE" in rig.output[start:], timeout=10)
        os.write(rig.master, b"\x03")
        rig.until(predicate=lambda: b"\x1b[?1049l" in rig.output[start:], timeout=10)
    finally:
        rig.close()
