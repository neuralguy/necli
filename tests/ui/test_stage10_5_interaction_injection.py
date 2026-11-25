from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import ask_text, confirm, select_menu
from necli.interfaces.cli.ui.task_indicator import TaskIndicator


class FakeShell:
    """Record shell interaction calls used by the tests"""

    def __init__(self, result=None):
        """Initialize recorded calls and overlay state"""
        self.result = result
        self.overlay = None
        self.set_calls = []
        self.clear_calls = []
        self.run_overlay = AsyncMock(side_effect=self._run_overlay)

    async def _run_overlay(self, *, overlay):
        """Return a configured result from an overlay"""
        self.overlay = overlay
        return self.result

    def set_dynamic(self, *, key, renderable):
        """Record a dynamic-row update"""
        self.set_calls.append((key, renderable))

    def clear_dynamic(self, *, key):
        """Record a dynamic-row removal"""
        self.clear_calls.append(key)


class FakeLocalization:
    """Return deterministic localized labels"""

    def t(self, *, key, **kwargs):
        """Return the translation key for assertions"""
        return key


@pytest.fixture
def ui():
    """Provide explicit presentation dependencies"""
    return UiDependencies(
        settings=SimpleNamespace(
            get=lambda *, key, **kwargs: {
                "activity_icons.working": "◯",
                "symbols.separator": " · ",
                "styles.secondary": "dim",
            }.get(key)
        ),
        localization=FakeLocalization(),
        display=None,
    )


def test_task_indicator_uses_injected_shell(ui):
    """Check task row updates and cleanup"""
    shell = FakeShell()
    indicator = TaskIndicator(key="task", title="Build", shell=shell, ui=ui)
    indicator._render()
    indicator.finish()
    assert shell.set_calls[0][0] == "task"
    assert shell.clear_calls == ["task"]


@pytest.mark.asyncio
async def test_overlay_entrypoints_use_injected_shell_and_ui(ui):
    """Check overlay interactions receive injected shell and localization"""
    shell = FakeShell(result=0)
    assert await select_menu(items=[{"label": "one"}], shell=shell, ui=ui) == 0
    assert shell.run_overlay.await_args.kwargs["overlay"].ui is ui
    shell.result = "value"
    assert await ask_text(label="Label", shell=shell, ui=ui) == "value"
    shell.result = 0
    assert await confirm(question="Proceed?", shell=shell, ui=ui)
