import asyncio
import os
import sys
from types import SimpleNamespace

import pytest
import tomlkit

from necli.bootstrap import interactive_bootstrap
from necli.infrastructure.configuration.ui import UiSettingsAdapter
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
        return next(self.choices)

    async def ask_text(self, **kwargs):
        self.calls.append(("text", kwargs))
        return ""


def test_real_startup_path_completes_before_any_shell(monkeypatch, tmp_path):
    """Initialize startup and persist language, theme, and the skipped provider default"""
    general = Settings()
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    providers = Providers()
    ui = ScriptedUi([1, 0, 1])  # Russian, default theme, skip provider auth.
    lifecycle_calls = []
    lifecycle = SimpleNamespace(initialize_data=lambda: lifecycle_calls.append("init"))
    select_menu = ui.select_menu

    async def select_after_initialization(**kwargs):
        """Require data initialization before either selection menu opens"""
        assert lifecycle_calls == ["init"]
        return await select_menu(**kwargs)

    ui.select_menu = select_after_initialization
    bootstrap = SimpleNamespace(
        settings=settings,
        providers=providers,
        resolve_model=lambda model: model,
        list_models=lambda: ["model"],
    )
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)

    async def run():
        """Run startup with invocation-owned appearance settings"""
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
    assert general.writes == [
        ("language", "ru"),
        ("active_api", "sample"),
        ("active_api_model", "sample-model"),
        ("onboarded", True),
    ]
    assert providers.created
    assert not providers.authenticated
    assert tomlkit.parse(string=(tmp_path / "ui.toml").read_text(encoding="utf-8"))["extend"] == (
        f"builtin:themes/{list_themes(settings=settings)[0]}.toml"
    )


def test_theme_step_uses_invocation_settings_for_read_and_write(monkeypatch, tmp_path):
    """Persist the selected theme only in the invocation's appearance file"""
    first_general = Settings()
    second_general = Settings()
    first_file = tmp_path / "first" / "ui.toml"
    second_file = tmp_path / "second" / "ui.toml"
    first_file.parent.mkdir()
    second_file.parent.mkdir()
    themes_dir = first_file.parent / "themes"
    themes_dir.mkdir()
    (themes_dir / "custom.toml").write_text(
        data='extend = "builtin:base.toml"\n[colors]\naccent = "#8bd5ff"\n',
        encoding="utf-8",
    )
    first = UiSettingsAdapter(general=first_general, file=first_file)
    second = UiSettingsAdapter(general=second_general, file=second_file)
    names = list_themes(settings=first)
    choice = names.index("themes/custom")
    ui = ScriptedUi([choice])
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    with use_ui_settings(settings=second):
        assert asyncio.run(onboarding._step_theme(settings=first, ui=ui)) == (False, choice)
    assert tomlkit.parse(string=first_file.read_text(encoding="utf-8"))["extend"] == (
        "themes/custom.toml"
    )
    assert UiSettingsAdapter(general=first_general, file=first_file).get(key="extend") == (
        "themes/custom.toml"
    )
    assert not second_file.exists()
    assert first_general.writes == []
    assert second_general.writes == []


def test_oauth_authentication_is_awaited_inside_running_startup_loop(monkeypatch, tmp_path):
    """Await OAuth and synchronize models with real invocation appearance settings"""
    general = Settings()
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    providers = Providers(auth_kind="oauth")
    ui = ScriptedUi([0])
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    monkeypatch.setattr(onboarding, "print_static", lambda **kw: None)

    async def run():
        """Run provider setup inside an existing event loop"""
        with use_ui_settings(settings=settings):
            return await onboarding._step_provider(settings=settings, providers=providers, ui=ui)

    assert asyncio.run(run()) == (False, 0)
    assert providers.authenticated and providers.synced
    assert general.writes == [("active_api", "sample"), ("active_api_model", "sample-model")]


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


def test_pseudoterminal_onboarding_persists_language_and_skips_provider(tmp_path):
    """Drive all three production widgets using a PTY, not monkeypatched overlays"""
    pexpect = pytest.importorskip("pexpect")
    program = """
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from necli.infrastructure.configuration.ui import UiSettingsAdapter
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
    general = Settings()
    settings = UiSettingsAdapter(general=general, file=Path(sys.argv[1]))
    with use_ui_settings(settings=settings):
        await run_onboarding_async(providers=Providers(), settings=settings, ui=DirectOnboardingUi())
    print("ONBOARDING_RESULT", general.values["onboarded"], general.values["language"], general.values["active_api"], general.values["active_api_model"])
asyncio.run(main())
"""
    # The child uses exactly the same direct terminal UI as a first launch.
    child = pexpect.spawn(
        sys.executable,
        ["-u", "-c", program, str(tmp_path / "ui.toml")],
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
        child.expect("ONBOARDING_RESULT True ru sample model")
        child.expect(pexpect.EOF)
    finally:
        child.close(force=True)
