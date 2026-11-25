import asyncio
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.output.vt100 import Vt100_Output

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.ui import poll
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import strip_ansi
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization


@pytest.fixture
async def poll_shell(tmp_path, bound_ui_settings):
    """Compose the real terminal shell and application for poll navigation"""
    bound_ui_settings.set_value(key="mascot.enabled", value=False)
    shell = Shell(
        working_dir=str(tmp_path),
        ui=UiDependencies(
            settings=bound_ui_settings,
            localization=Localization(settings=bound_ui_settings),
            display=SimpleNamespace(),
        ),
        slash_commands=[], history_path=tmp_path / "history",
        log_debug=Mock(), log_warning=Mock(), atomic_write=atomic_write_text,
    )
    output = Vt100_Output(
        stdout=StringIO(), get_size=lambda: Size(rows=30, columns=80), enable_cpr=False,
    )

    with create_pipe_input() as pipe:
        app = Application(layout=shell.layout, key_bindings=shell.kb, input=pipe, output=output)
        shell.app = app
        token = bind_shell(shell=shell)

        with set_app(app=app):
            try:
                yield shell, app
            finally:
                reset_shell(token=token)
                await app.cancel_and_wait_for_background_tasks()


async def wait_question(*, shell, task, question):
    """Wait for a live question overlay or propagate a failed poll"""
    async def wait():
        """Yield until the requested question has a pending input future"""
        while True:
            if task.done():
                await task
                raise AssertionError("Poll finished before the requested question")

            overlay = shell.overlay

            if overlay is not None and overlay.question == question and not overlay.future.done():
                return overlay

            await asyncio.sleep(delay=0)

    return await asyncio.wait_for(fut=wait(), timeout=2)


def press(*, app, key):
    """Dispatch a terminal key through production key bindings"""
    app.key_processor.feed(key_press=KeyPress(key=key))
    app.key_processor.process_keys()


@pytest.mark.asyncio
async def test_question_browsing_preserves_and_revises_answers(poll_shell):
    """Browse both boundaries and revise a confirmed answer without losing marks"""
    shell, app = poll_shell
    task = asyncio.create_task(coro=poll._run_poll(steps=[
        {"question": "Storage", "options": ["SQLite", "PostgreSQL"]},
        {"question": "Checks", "options": ["Lint", "Types"], "multiple": True},
    ]))

    try:
        await wait_question(shell=shell, task=task, question="Storage")
        app.render_counter += 1
        app.renderer.render(app=app, layout=shell.layout)
        screen = app.renderer._last_screen
        visible = "\n".join(
            "".join(char.char for _, char in sorted(line.items()))
            for _, line in sorted(screen.data_buffer.items())
        )
        assert "Storage" in visible
        assert "SQLite" in visible
        assert "PostgreSQL" in visible
        press(app=app, key=Keys.Left)
        first = await wait_question(shell=shell, task=task, question="Storage")
        assert first.time_left == 0
        press(app=app, key=Keys.Down)
        press(app=app, key=Keys.Right)
        second = await wait_question(shell=shell, task=task, question="Checks")
        press(app=app, key=" ")
        press(app=app, key=Keys.Right)
        second = await wait_question(shell=shell, task=task, question="Checks")
        assert second.checked == {0}
        press(app=app, key=Keys.Left)
        first = await wait_question(shell=shell, task=task, question="Storage")
        assert first.selected == 1
        press(app=app, key=Keys.Enter)
        second = await wait_question(shell=shell, task=task, question="Checks")
        assert second.checked == {0}
        press(app=app, key=Keys.Left)
        await wait_question(shell=shell, task=task, question="Storage")
        press(app=app, key=Keys.Up)
        press(app=app, key=Keys.Enter)
        await wait_question(shell=shell, task=task, question="Checks")
        press(app=app, key=Keys.Down)
        press(app=app, key=" ")
        press(app=app, key=Keys.Down)
        press(app=app, key=Keys.Down)
        press(app=app, key=Keys.Enter)
        assert await asyncio.wait_for(fut=task, timeout=2) == [
            {"question": "Storage", "answer": "SQLite"},
            {"question": "Checks", "answer": "Lint, Types"},
        ]
        assert shell.overlay is None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_confirming_last_question_returns_to_unanswered_question(poll_shell):
    """Do not finish or silently skip questions when browsing past them"""
    shell, app = poll_shell
    task = asyncio.create_task(coro=poll._run_poll(steps=[
        {"question": "First", "options": ["one"]},
        {"question": "Last", "options": ["two"]},
    ]))

    try:
        await wait_question(shell=shell, task=task, question="First")
        press(app=app, key=Keys.Right)
        await wait_question(shell=shell, task=task, question="Last")
        press(app=app, key=Keys.Enter)
        await wait_question(shell=shell, task=task, question="First")
        press(app=app, key=Keys.Escape)
        assert await asyncio.wait_for(fut=task, timeout=2) == [
            {"question": "First", "answer": "(отменено)"},
            {"question": "Last", "answer": "two"},
        ]
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("multiple", [False, True])
async def test_custom_answer_survives_browsing(monkeypatch, bound_ui_settings, multiple):
    """Retain a custom answer and selection after leaving its question"""
    overlay = poll._PollOverlay(question="Custom", options=["preset"], multiple=multiple, navigation=True)
    overlay.shell = SimpleNamespace(ui=object(), invalidate=lambda: None)
    overlay.future = asyncio.get_running_loop().create_future()

    async def answer(**kwargs):
        """Supply text through the custom-input boundary"""
        return "custom value"

    monkeypatch.setattr(target=poll, name="ask_text", value=answer)
    await overlay._custom_answer()
    overlay.future = asyncio.get_running_loop().create_future()
    overlay.handle_key(key="right", event=None)
    assert overlay.future.result() == poll._QuestionNavigation(direction=1)
    assert overlay.options == ["preset", "custom value"]
    overlay.future = asyncio.get_running_loop().create_future()
    overlay.handle_key(key="enter", event=None)
    expected = "custom value"

    if multiple:
        expected = ["custom value"]

    assert overlay.future.result() == expected


@pytest.mark.asyncio
async def test_standalone_navigation_retains_marks(monkeypatch, bound_ui_settings):
    """Navigate the standalone input loop without losing checked options"""
    keys = iter([" ", "right", "left", "down", "down", "enter", "enter"])
    monkeypatch.setattr(target=poll, name="get_shell", value=lambda: None)
    monkeypatch.setattr(target=poll.sys, name="stdin", value=SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(target=poll, name="raw_mode", value=nullcontext)
    monkeypatch.setattr(target=poll, name="wait_for_key", value=lambda **kwargs: True)
    monkeypatch.setattr(target=poll, name="drain_keys", value=lambda: next(keys))
    monkeypatch.setattr(target=poll, name="_clear_lines", value=lambda **kwargs: None)
    assert await poll._run_poll(steps=[
        {"question": "First", "options": ["one"], "multiple": True},
        {"question": "Last", "options": ["two"]},
    ]) == [
        {"question": "First", "answer": "one"},
        {"question": "Last", "answer": "two"},
    ]


@pytest.mark.parametrize("language,title", [("en", "Question 2/3"), ("ru", "Вопрос 2/3")])
def test_card_exposes_question_number_and_content(tmp_path, language, title):
    """Expose question progress and option text in each supported language"""
    general = Mock()
    general.get.side_effect = lambda *, key, default=None: {"language": language}.get(key, default)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")

    with use_ui_settings(settings=settings):
        rendered = strip_ansi(s=poll._render_poll(
            question="Choose storage", options=["SQLite", "PostgreSQL"], selected=0,
            step_info="2/3", width=60, with_hint=False,
        ))

    assert title in rendered
    assert "Choose storage" in rendered
    assert "SQLite" in rendered
    assert "PostgreSQL" in rendered
