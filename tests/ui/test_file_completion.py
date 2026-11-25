import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from necli.interfaces.cli.ui.completer import FileAtCompleter, _find_at_reference
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.file_context import parse_at_references
from necli.interfaces.shared.localization import Localization


@pytest.mark.parametrize(
    ("query", "filename", "expected"),
    [
        ("@зам", "заметки.txt", "@заметки.txt"),
        ("@my", "my notes.txt", '@"my notes.txt"'),
        ('@"my n', "my notes.txt", '@"my notes.txt"'),
        ("@'my n", "my notes.txt", "@'my notes.txt'"),
        ('@"my notes.txt"', "my notes.txt", '@"my notes.txt"'),
        ("Read @all_", "all_notes.txt", "Read @all_notes.txt"),
    ],
)
def test_selected_file_completion_resolves_to_the_file(tmp_path, bound_ui_settings, query, filename, expected):
    """Apply an actual completion and resolve the resulting at-reference"""
    path = tmp_path / filename
    path.touch()
    ui = UiDependencies(
        settings=bound_ui_settings,
        localization=Localization(settings=bound_ui_settings),
        display=object(),
    )
    completer = FileAtCompleter(working_dir=str(tmp_path), ui=ui)
    document = Document(text=query)
    completions = list(completer.get_completions(document=document, complete_event=CompleteEvent()))
    assert len(completions) == 1
    buffer = Buffer(document=document)
    buffer.apply_completion(completion=completions[0])
    assert buffer.text == expected
    refs = parse_at_references(text=buffer.text, working_dir=str(tmp_path))
    assert len(refs) == 1
    assert refs[0].resolved_path == path
    assert refs[0].error is None


@pytest.mark.parametrize("kind", ["absolute", "nested", "home"])
def test_path_completion_with_spaces(tmp_path, bound_ui_settings, monkeypatch, kind):
    """Complete absolute, nested, and home-relative paths with quoted spaces"""
    monkeypatch.setenv(name="HOME", value=str(tmp_path))
    directory = tmp_path / "my files"
    directory.mkdir()
    path = directory / "заметки.txt"
    path.touch()

    if kind == "absolute":
        prefix = f"{directory}/"
    elif kind == "nested":
        prefix = "my files/"
    else:
        prefix = "~/my files/"

    query = f'@"{prefix}зам'
    ui = UiDependencies(
        settings=bound_ui_settings,
        localization=Localization(settings=bound_ui_settings),
        display=object(),
    )
    completer = FileAtCompleter(working_dir=str(tmp_path), ui=ui)
    document = Document(text=query)
    completions = list(completer.get_completions(document=document, complete_event=CompleteEvent()))
    assert len(completions) == 1
    buffer = Buffer(document=document)
    buffer.apply_completion(completion=completions[0])
    assert buffer.text == f'@"{prefix}заметки.txt"'
    refs = parse_at_references(text=buffer.text, working_dir=str(tmp_path))
    assert len(refs) == 1
    assert refs[0].resolved_path == path
    assert refs[0].error is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Read @", ""),
        ("Read @зам", "зам"),
        ('Read @"my notes', '"my notes'),
        ('Read @"my notes"', '"my notes"'),
        ("user@example.com", None),
        ("@notes.txt explain", None),
        ('@"my notes.txt" explain', None),
    ],
)
def test_completion_only_tracks_the_active_reference(text, expected):
    """Stop completing after a reference while retaining spaces inside quotes"""
    assert _find_at_reference(text=text, cursor_pos=len(text)) == expected
