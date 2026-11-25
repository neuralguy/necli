import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.core.models.telegram import IncomingMessage
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.submissions import (
    SUBMIT_BG_RESUME,
    SUBMIT_EOF,
    SUBMIT_SLASH,
    SUBMIT_TG,
    SUBMIT_USER,
)
from tests.ui.test_themes import MemorySettings


@pytest.mark.parametrize(argnames="kind", argvalues=[SUBMIT_USER, SUBMIT_TG, SUBMIT_SLASH, "photo", SUBMIT_BG_RESUME])
@pytest.mark.asyncio
async def test_submission_refreshes_appearance_before_dispatch(tmp_path, kind):
    """Refresh user input before presentation while preserving background snapshots"""
    file = tmp_path / "ui.toml"
    settings = UiSettingsAdapter(general=MemorySettings(), file=file)
    original = settings.get(key="colors.accent")
    revision = settings.appearance_revision()
    file.write_text(
        data='extend = "builtin:themes/necli.toml"\n[colors]\naccent = "#123456"\n',
        encoding="utf-8",
    )
    observed = []

    def observe(**kwargs):
        """Read the current color at the queue and immediate command boundaries"""
        observed.append(settings.get(key="colors.accent"))

    async def immediate(*, text):
        """Read appearance when an immediate command begins"""
        observe(text=text)

    submissions = asyncio.Queue()
    adapter = InteractiveAdapter(
        shell=SimpleNamespace(submissions=submissions),
        queue=SimpleNamespace(
            pending=[], submit_user=observe, submit_telegram=observe, submit_slash=observe,
        ),
        background_command="resume",
        run_immediate=immediate,
        interrupt=Mock(),
        mirror_user=observe,
        mark_working=Mock(),
        on_task_done=lambda task: task.result(),
        refresh_appearance=settings.refresh_appearance,
    )
    text = "hello"

    if kind == SUBMIT_SLASH:
        text = "/help"
    elif kind == "photo":
        kind = SUBMIT_TG
        text = IncomingMessage(text="photo caption", chat_id=7, user_id=3, username="")

    submissions.put_nowait(item=(kind, text))
    submissions.put_nowait(item=(SUBMIT_EOF, None))
    await adapter.run()
    await asyncio.gather(*adapter.immediate_tasks)

    if kind == SUBMIT_BG_RESUME:
        assert observed == [original]
        assert settings.appearance_revision() == revision
    else:
        expected = ["#123456"]

        if kind == SUBMIT_USER:
            expected.append("#123456")

        assert observed == expected
        assert settings.appearance_revision() > revision
