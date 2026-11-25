import asyncio
from types import SimpleNamespace

import pytest

from necli.core.models.update import UpdateInfo
from necli.interfaces.cli.commands import update_ui


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, **kwargs):
        self.events.append(kwargs)


class Updates:
    def __init__(self, info=None, *, enabled=True):
        self.info = info or UpdateInfo(available=True, remote_sha="revision")
        self.enabled = enabled
        self.actions = []

    def check(self):
        self.actions.append("check")
        return self.info

    def should_prompt(self, *, info):
        self.actions.append("should_prompt")
        return self.enabled and info.available

    def mark_skipped_until_next(self, *, remote_sha):
        self.actions.append(("skip", remote_sha))

    def apply_update(self, *, branch):
        self.actions.append(("apply", branch))
        return True, ""


def invocation(*, language, settings):
    class Shell:
        def __init__(self):
            self.messages = []
            self.ui = SimpleNamespace(
                settings=settings,
                localization=SimpleNamespace(
                    t=lambda *, key, **kw: f"{language}:{key}:{kw.get('short', '')}"
                )
            )

        def print_static(self, *, renderable):
            self.messages.append(renderable)

    return Shell(), Diagnostics()


@pytest.mark.parametrize("choice", [None, 1, 2, 0])
def test_update_choice_applies_skips_or_dismisses(monkeypatch, choice, bound_ui_settings):
    shell, _ = invocation(language="en", settings=bound_ui_settings)
    seen = []
    updates = Updates()
    info = UpdateInfo(available=True, branch="main", remote_sha="abc123456", commits=["Fix issue"])

    async def select_menu(*, shell, ui, items, title):
        seen.append((shell, ui, items, title))
        return choice

    monkeypatch.setattr(update_ui, "select_menu", select_menu)
    asyncio.run(update_ui.offer_update(info, shell=shell, ui=shell.ui, updates=updates))
    assert seen[0][0] is shell and seen[0][1] is shell.ui
    assert len(seen) == 1
    assert shell.messages[0] == f"  {bound_ui_settings.get(key='menu_icons.unknown')} Fix issue"

    if choice == 2:
        assert updates.actions == [("skip", "abc123456")]
    elif choice == 0:
        assert updates.actions == [("apply", "main")]
    else:
        assert updates.actions == []


def test_simultaneous_update_offers_do_not_share_shell_or_language(monkeypatch, bound_ui_settings):
    one, _ = invocation(language="en", settings=bound_ui_settings)
    two, _ = invocation(language="ru", settings=bound_ui_settings)
    targets = []
    updates = Updates()

    async def select_menu(*, shell, ui, items, title):
        targets.append((shell, title, [x["label"] for x in items]))
        await asyncio.sleep(0)
        return 1

    monkeypatch.setattr(update_ui, "select_menu", select_menu)
    info = UpdateInfo(available=True, branch="main", remote_sha="abcdef0", commits=[])

    async def run():
        await asyncio.gather(
            update_ui.offer_update(info, updates=updates, shell=one, ui=one.ui),
            update_ui.offer_update(info, updates=updates, shell=two, ui=two.ui),
        )

    asyncio.run(run())
    assert targets[0][0] is one and targets[1][0] is two
    assert targets[0][1] == "en:update.available:abcdef0"
    assert targets[1][1] == "ru:update.available:abcdef0"


def test_startup_check_routes_offer_and_preserves_diagnostic_context(monkeypatch, bound_ui_settings):
    one, diag_one = invocation(language="en", settings=bound_ui_settings)
    two, diag_two = invocation(language="ru", settings=bound_ui_settings)
    info = UpdateInfo(available=True, remote_sha="revision")
    calls = []
    updates_one, updates_two = Updates(info), Updates(info)

    async def offer_update(*, info, updates, shell, ui):
        calls.append((info, shell, ui))
        if shell is two:
            raise ValueError("broken offer")

    monkeypatch.setattr(update_ui, "offer_update", offer_update)

    async def run():
        await asyncio.gather(
            update_ui.startup_check(
                fetch_task=asyncio.create_task(asyncio.sleep(0, result=info)),
                shell=one,
                ui=one.ui,
                diagnostics=diag_one,
                updates=updates_one,
            ),
            update_ui.startup_check(
                fetch_task=asyncio.create_task(asyncio.sleep(0, result=info)),
                shell=two,
                ui=two.ui,
                diagnostics=diag_two,
                updates=updates_two,
            ),
        )

    asyncio.run(run())
    assert calls == [(info, one, one.ui), (info, two, two.ui)]
    assert diag_one.events == []
    assert len(diag_two.events) == 1
    assert diag_two.events[0]["event_name"] == "cli.update.offer_failed"
    assert "ValueError" in diag_two.events[0]["values"]["traceback"]


def test_startup_check_failure_is_scoped_and_timeout_is_silent(monkeypatch, bound_ui_settings):
    shell, diag = invocation(language="en", settings=bound_ui_settings)
    updates = Updates()

    def broken_check():
        raise RuntimeError("broken check")

    updates.check = broken_check
    asyncio.run(
        update_ui.startup_check(shell=shell, ui=shell.ui, diagnostics=diag, updates=updates)
    )
    assert [x["event_name"] for x in diag.events] == ["cli.update.check_failed"]
    assert diag.events[0]["values"]["error_type"] == "RuntimeError"

    async def time_out():
        task = asyncio.create_task(asyncio.sleep(100))
        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(
                    update_ui.asyncio,
                    "wait_for",
                    lambda **kw: (_ for _ in ()).throw(TimeoutError()),
                )
                await update_ui.startup_check(
                    fetch_task=task, shell=shell, ui=shell.ui, diagnostics=diag, updates=updates
                )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(time_out())
    assert len(diag.events) == 1
