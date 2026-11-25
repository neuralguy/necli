import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.commands.definitions import interactive
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.menus import autoprune
from necli.interfaces.cli.commands.slash import _handle_slash


class RecordingDiagnostics:
    def __init__(self):
        self.events = []

    def record(self, **values):
        self.events.append(values)


class Settings:
    def __init__(self):
        self.values = {}

    def set_value(self, *, key, value):
        self.values[key] = value


def test_slash_invocations_record_commands_in_their_own_diagnostics():
    first, second = RecordingDiagnostics(), RecordingDiagnostics()

    async def invoke(text, sink):
        return await _handle_slash(
            cmd=text,
            model="same-model",
            session=object(),
            skills=object(),
            services=SimpleNamespace(diagnostics=sink, tools=object(), integrations=object()),
            shell=SimpleNamespace(print_block=lambda *, renderable: None, show_notice=lambda **kwargs: None, ui=SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: ""))),
        )

    assert asyncio.run(invoke("/missing-one", first)) == SlashResult()
    assert asyncio.run(invoke("/missing-two", second)) == SlashResult()
    assert [event["values"]["command"] for event in first.events] == ["/missing-one"]
    assert [event["values"]["command"] for event in second.events] == ["/missing-two"]
    assert first.events[0]["event_name"] == "cli.slash.invoked"


def test_autoprune_changes_write_to_their_own_settings_and_diagnostics():
    first_settings, second_settings = Settings(), Settings()
    first, second = RecordingDiagnostics(), RecordingDiagnostics()
    autoprune._set_profile_value(
        profile="all",
        key="autoprune_file_dedup",
        value=False,
        settings=first_settings,
        diagnostics=first,
    )
    autoprune._set_feature_profile(
        key="autoprune_file_dedup",
        profile="no_cache",
        settings=second_settings,
        diagnostics=second,
    )
    assert first_settings.values == {"autoprune_all_file_dedup": False}
    assert second_settings.values == {"autoprune_file_dedup_mode": "no_cache"}
    assert [event["event_name"] for event in first.events] == ["cli.autoprune.setting_changed"]
    assert [event["event_name"] for event in second.events] == ["cli.autoprune.profile_changed"]
    assert first.events[0]["values"] == {"key": "autoprune_all_file_dedup", "value": False}
    assert second.events[0]["values"] == {"feature": "autoprune_file_dedup", "profile": "no_cache"}


def test_autoprune_command_passes_context_services_to_menu(monkeypatch):
    own = RecordingDiagnostics()
    settings = Settings()
    shell = SimpleNamespace(ui=object())
    observed = []

    async def invoke_menu(**kwargs):
        observed.append(kwargs)
        return None

    monkeypatch.setattr(interactive, "autoprune_interactive", invoke_menu)
    context = SimpleNamespace(
        services=SimpleNamespace(settings=settings, diagnostics=own),
        shell=shell,
    )
    assert asyncio.run(interactive.autoprune(context)) == SlashResult()
    assert observed == [dict(settings=settings, shell=shell, ui=shell.ui, diagnostics=own)]
