from dataclasses import FrozenInstanceError

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from necli.interfaces.cli.ui.completer import SlashCommandCompleter
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class MemorySettings:
    """Supply isolated settings without an infrastructure dependency"""

    def __init__(self, *, language: str) -> None:
        """Initialize settings owned by one test"""
        self.values = {"language": language}

    def get(self, *, key: str, default: object = None) -> object:
        """Read the current setting or caller default"""
        return self.values.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        """Update one setting in the isolated store"""
        self.values[key] = value


def test_dependencies_retain_injected_objects_and_are_frozen() -> None:
    """Verify the holder retains its dependencies and prevents reassignment"""
    settings = MemorySettings(language="en")
    display = object()
    ui = UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=display
    )
    assert ui.settings is settings
    assert ui.display is display

    with pytest.raises(expected_exception=FrozenInstanceError):
        ui.settings = MemorySettings(language="ru")


def test_dependency_localization_reads_owned_settings() -> None:
    """Verify localization remains configured independently for separate UI owners"""
    english = MemorySettings(language="en")
    russian = MemorySettings(language="ru")
    first = UiDependencies(
        localization=Localization(settings=english), settings=english, display=object()
    )
    second = UiDependencies(
        localization=Localization(settings=russian), settings=russian, display=object()
    )
    assert first.localization.get_lang() == "en"
    assert second.localization.get_lang() == "ru"
    assert first.localization.t(key="ac.folder") != second.localization.t(key="ac.folder")
    english.set_value(key="language", value="ru")
    assert first.localization.t(key="ac.folder") == second.localization.t(key="ac.folder")


def test_slash_completions_preserve_injected_order() -> None:
    """Verify slash completion uses only the ordered names and labels supplied by its caller"""
    completer = SlashCommandCompleter(
        slash_commands=(
            ("/second", "Second label"),
            ("/start", "Start label"),
            ("/other", "Other label"),
        )
    )
    completions = list(
        completer.get_completions(document=Document(text="/s"), complete_event=CompleteEvent())
    )
    assert [completion.text for completion in completions] == ["/second", "/start"]
    assert [completion.display_meta_text for completion in completions] == [
        "Second label",
        "Start label",
    ]


def test_slash_completion_localizes_descriptions_and_tracks_language_changes() -> None:
    """Descriptions use the owning UI locale instead of displaying help.* keys."""
    settings = MemorySettings(language="en")
    localization = Localization(settings=settings)
    completer = SlashCommandCompleter(
        slash_commands=(("/help", "help.help"), ("/new", "help.new")),
        localization=localization,
    )

    def labels() -> list[str]:
        return [
            item.display_meta_text
            for item in completer.get_completions(
                document=Document(text="/"),
                complete_event=CompleteEvent(),
            )
        ]

    english_labels = labels()
    assert english_labels == [localization.t(key="help.help"), localization.t(key="help.new")]
    settings.set_value(key="language", value="ru")
    assert labels() == [localization.t(key="help.help"), localization.t(key="help.new")]
    assert labels() != english_labels
