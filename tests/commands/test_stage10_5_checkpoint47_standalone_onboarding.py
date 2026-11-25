import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

from necli.bootstrap import interactive_bootstrap
from necli.interfaces.cli.commands import onboarding
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.configuration.themes import list_themes
from necli.interfaces.cli.ui.onboarding_standalone import DirectOnboardingUi


class Settings:
    def __init__(self, **values):
        self.values = dict(values)
        self.writes = []

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value
        self.writes.append((key, value))


class Providers:
    def __init__(self, auth_kind="api_key"):
        self.auth_kind = auth_kind
        self.created = False
        self.authenticated = False
        self.synced = False

    def templates(self):
        return [
            SimpleNamespace(
                id="sample",
                name="Sample",
                base_url="https://example.invalid",
                onboarding_order=0,
                capabilities=SimpleNamespace(auth_kind=self.auth_kind),
            )
        ]

    def list_providers(self):
        return [SimpleNamespace(descriptor=SimpleNamespace(id="sample"))] if self.created else []

    def execute(self, *, command):
        self.created = True

    def get_provider(self, *, provider_id):
        return SimpleNamespace(default_model="sample-model", models=[])

    async def authenticate(self, *, provider_id):
        await asyncio.sleep(0)
        self.authenticated = True

    def sync_models(self, *, provider_id, replace):
        self.synced = True


class ScriptedUi:
    def __init__(self, choices):
        self.choices = iter(choices)
        self.calls = []

    async def select_menu(self, **kwargs):
        self.calls.append(("select", kwargs))
        return next(self.choices)

    async def panel_menu(self, **kwargs):
        self.calls.append(("panel", kwargs))
        assert kwargs["render_fn"](0)  # Exercise the real theme renderer.
        return next(self.choices)

    async def ask_text(self, **kwargs):
        self.calls.append(("text", kwargs))
        return ""


def test_real_startup_path_completes_before_any_shell(monkeypatch):
    settings = Settings()
    providers = Providers()
    ui = ScriptedUi([1, 0, 1])  # Russian, default theme, skip provider auth.
    lifecycle_calls = []
    lifecycle = SimpleNamespace(initialize_data=lambda: lifecycle_calls.append("init"))
    bootstrap = SimpleNamespace(
        settings=settings,
        providers=providers,
        resolve_model=lambda model: model,
        list_models=lambda: ["model"],
    )
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)

    async def run():
        with use_ui_settings(settings=settings):
            return await interactive_bootstrap.resolve_startup(
                model="model",
                workdir="/example",
                api_provider=None,
                console=SimpleNamespace(print=lambda msg: None),
                lifecycle=lifecycle,
                bootstrap=bootstrap,
                onboarding_ui=ui,
            )

    assert asyncio.run(run()) == ("model", "/example")
    assert lifecycle_calls == ["init"]
    assert [kind for kind, _ in ui.calls] == ["select", "panel", "select"]
    assert settings.values["language"] == "ru"
    assert "onboarded" not in settings.values
    assert "active_api" not in settings.values
    assert "active_api_model" not in settings.values
    assert not providers.created


def test_theme_step_uses_invocation_settings_for_read_and_write(monkeypatch):
    first = Settings(theme=list_themes()[0])
    second = Settings(theme=list_themes()[0])
    ui = ScriptedUi([1])
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    with use_ui_settings(settings=first):
        assert asyncio.run(onboarding._step_theme(settings=first, ui=ui)) == (False, 1)
    assert first.writes == [("theme", list_themes()[1]), ("theme_custom", {})]
    assert second.writes == []


def test_oauth_authentication_is_awaited_inside_running_startup_loop(monkeypatch):
    settings = Settings()
    providers = Providers(auth_kind="oauth")
    ui = ScriptedUi([0])
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    monkeypatch.setattr(onboarding, "print_static", lambda **kw: None)

    async def run():
        with use_ui_settings(settings=settings):
            return await onboarding._step_provider(settings=settings, providers=providers, ui=ui)

    assert asyncio.run(run()) == (False, 0)
    assert providers.authenticated and providers.synced
    assert settings.values["active_api_model"] == "sample-model"


def test_direct_ui_has_no_implicit_shell_dependency(monkeypatch):
    from necli.interfaces.cli.ui import onboarding_standalone as terminal

    calls = []
    monkeypatch.setattr(terminal, "select_menu", lambda **kw: calls.append(("select", kw)) or 0)
    monkeypatch.setattr(
        terminal, "_panel_menu_direct", lambda **kw: calls.append(("panel", kw)) or 1
    )
    monkeypatch.setattr(terminal.getpass, "getpass", lambda *, prompt: "super-secret")
    ui = DirectOnboardingUi()

    async def run():
        return (
            await ui.select_menu(items=[{"label": "Only"}]),
            await ui.panel_menu(render_fn=lambda n: str(n), hint_text="step", total=2),
            await ui.ask_text(label="API key", password=True),
        )

    assert asyncio.run(run()) == (0, 1, "super-secret")
    assert [kind for kind, kw in calls] == ["select", "panel"]
    assert "shell" not in calls[0][1] and "shell" not in calls[1][1]


def test_direct_ui_handles_cancelled_secret(monkeypatch):
    from necli.interfaces.cli.ui import onboarding_standalone as terminal

    def interrupt(*, prompt):
        raise KeyboardInterrupt()

    monkeypatch.setattr(terminal.getpass, "getpass", interrupt)
    assert asyncio.run(DirectOnboardingUi().ask_text(label="Token", password=True)) is None


def test_real_pseudoterminal_first_run():
    """Drive all three production widgets using a PTY, not monkeypatched overlays."""
    pexpect = pytest.importorskip("pexpect")
    program = """
import asyncio
from types import SimpleNamespace
from necli.interfaces.cli.commands.onboarding import run_onboarding_async
from necli.interfaces.cli.ui.onboarding_standalone import DirectOnboardingUi
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
class Settings:
    def __init__(self): self.values = {}
    def get(self, *, key, default=None): return self.values.get(key, default)
    def set_value(self, *, key, value): self.values[key] = value
class Providers:
    def __init__(self): self.created = False
    def templates(self): return [SimpleNamespace(id="sample", name="Sample", base_url="x", onboarding_order=0, capabilities=SimpleNamespace(auth_kind="api_key"))]
    def list_providers(self): return [SimpleNamespace(descriptor=SimpleNamespace(id="sample"))] if self.created else []
    def execute(self, *, command): self.created = True
    def get_provider(self, *, provider_id): return SimpleNamespace(default_model="model", models=[])
async def main():
    settings = Settings()
    with use_ui_settings(settings=settings):
        await run_onboarding_async(providers=Providers(), settings=settings, ui=DirectOnboardingUi())
    print("CHECKPOINT47_PTY", settings.values["onboarded"], settings.values["language"], settings.values.get("active_api", "unset"))
asyncio.run(main())
"""
    # The child uses exactly the same direct terminal UI as a first launch.
    child = pexpect.spawn(
        sys.executable,
        ["-u", "-c", program],
        cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        env={**os.environ, "PYTHONPATH": "src:."},
        timeout=12,
        encoding="utf-8",
        dimensions=(40, 120),
    )
    try:
        child.expect("English")
        child.send("\x1b[B")
        child.send("\r")
        child.expect("Темы")
        child.send("\r")
        child.expect("Sample")
        child.send("\x1b[B")
        child.send("\r")
        child.expect("CHECKPOINT47_PTY True ru unset")
        child.expect(pexpect.EOF)
    finally:
        child.close(force=True)
