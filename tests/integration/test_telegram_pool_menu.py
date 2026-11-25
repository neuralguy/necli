import os

import pytest

from necli.application.telegram_pool import TelegramPoolService
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig

pytestmark = pytest.mark.slow


def test_two_real_terminals_share_live_catalog(tmp_path):
    """Show the same reservation changes in two independent terminal processes"""
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first = TerminalRig(tmp_path=first_dir, responder=lambda payload: ("FIRST", []))
    second = TerminalRig(tmp_path=second_dir, responder=lambda payload: ("SECOND", []))
    second.home = first.home
    service = TelegramPoolService(
        repository=SqliteTelegramPool(directory=first.home / "telegram"),
        instance_id="shared-owner", pid=os.getpid(), workdir="/shared-workdir",
    )
    service.save(token="123:secret", name="Shared pool bot", chat_id="9")
    lease = None

    try:
        first.start(timeout=40)
        second.start(timeout=40)
        first.send(text="/tg")
        second.send(text="/tg")

        for rig in (first, second):
            rig.until(predicate=lambda rig=rig: b"Shared pool bot" in rig.output and b"Free" in rig.output)

        lease = service.acquire(bot_id=123)
        assert lease is not None
        lease.set_state(state="running")
        entry = service.list_bots()[0]
        assert entry.occupied and entry.owner is not None
        assert entry.owner.instance_id == "shared-owner"
        assert entry.owner.state == "running"

        for rig in (first, second):
            rig.until(predicate=lambda rig=rig: b"Owned by another instance" in rig.output)

        offsets = [len(first.output), len(second.output)]
        lease.release()

        for rig, offset in zip((first, second), offsets, strict=True):
            rig.until(predicate=lambda rig=rig, offset=offset: b"Free" in rig.output[offset:])
    finally:
        if lease is not None:
            lease.release()

        first.close()
        second.close()


def test_real_terminal_pool_menu_shows_external_owner_and_returns_to_input(tmp_path):
    """Open the production pool UI and observe another instance's live ownership"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda payload: ("POOL_MENU_REPLY", []))
    service = TelegramPoolService(
        repository=SqliteTelegramPool(directory=rig.home / "telegram"),
        instance_id="external-instance", pid=os.getpid(), workdir="/external-workdir",
    )
    service.save(token="123:secret", name="Pool test bot", chat_id="9")
    lease = None

    try:
        rig.start(timeout=40)
        rig.send(text="/tg")
        rig.until(predicate=lambda: b"Pool test bot" in rig.output and b"Free" in rig.output)
        lease = service.acquire(bot_id=123)
        assert lease is not None
        lease.set_state(state="running")
        entry = service.list_bots()[0]
        assert entry.occupied and entry.owner is not None
        assert entry.owner.instance_id == "external-instance"
        assert entry.owner.state == "running"
        rig.until(predicate=lambda: b"Owned by another instance" in rig.output)
        offset = len(rig.output)
        lease.release()
        rig.until(predicate=lambda: b"Free" in rig.output[offset:])
        rig.return_to_input()
        rig.send(text="hello after pool menu")
        rig.until(predicate=lambda: b"POOL_MENU_REPLY" in rig.output, timeout=15)
    finally:
        if lease is not None:
            lease.release()

        rig.close()
