from types import SimpleNamespace

import pytest

from necli.interfaces.cli.ui.file_context import expand_at_references, parse_at_references


@pytest.mark.parametrize(
    ("filename", "reference"),
    [
        ("notes.txt", "@notes.txt"),
        ("заметки.txt", "@заметки.txt"),
        ("my notes.txt", '@"my notes.txt"'),
        ("my notes.txt", "@'my notes.txt'"),
        ("all_notes.txt", "@all_notes.txt"),
        ("all.py", "@all.py"),
        ("report+draft(1).txt", "@report+draft(1).txt"),
    ],
)
def test_file_reference_expands_complete_filename(tmp_path, filename, reference):
    """Include the complete referenced file without truncating its path token"""
    (tmp_path / filename).write_text(data="FILE_CONTENT", encoding="utf-8")
    text = f"Read {reference} please"
    events = []
    expanded, context, refs = expand_at_references(
        text=text,
        working_dir=str(tmp_path),
        diagnostics=SimpleNamespace(record=lambda **event: events.append(event)),
    )
    assert expanded == text
    assert context == f"--- @{filename} ---\nFILE_CONTENT\n--- end @{filename} ---"
    assert len(refs) == 1
    assert refs[0].raw == reference
    assert refs[0].resolved_path == tmp_path / filename
    assert refs[0].error is None
    assert events == []


def test_absolute_and_relative_references_are_deduplicated(tmp_path):
    """Attach an in-project absolute path only once with its relative equivalent"""
    path = tmp_path / "notes.txt"
    path.write_text(data="CONTENT", encoding="utf-8")
    reference = f'@"{path}"'
    refs = parse_at_references(text=f"{reference} @notes.txt", working_dir=str(tmp_path))
    assert len(refs) == 1
    assert refs[0].raw == reference
    assert refs[0].resolved_path == path
    assert refs[0].error is None


def test_home_relative_reference_resolves_inside_project(tmp_path, monkeypatch):
    """Resolve a home-relative reference before applying the workspace boundary"""
    monkeypatch.setenv(name="HOME", value=str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    path = project / "notes.txt"
    path.touch()
    refs = parse_at_references(text="@~/project/notes.txt", working_dir=str(project))
    assert len(refs) == 1
    assert refs[0].resolved_path == path
    assert refs[0].error is None


@pytest.mark.parametrize("kind", ["relative", "absolute", "symlink"])
def test_outside_project_reference_never_includes_content(tmp_path, kind):
    """Keep the workspace boundary for traversal, absolute paths, and symlinks"""
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "private.txt"
    outside.write_text(data="PRIVATE_CONTENT", encoding="utf-8")

    if kind == "relative":
        path = "../private.txt"
    elif kind == "absolute":
        path = str(outside)
    else:
        (project / "link.txt").symlink_to(target=outside)
        path = "link.txt"

    text = f'@"{path}"'
    expanded, context, refs = expand_at_references(
        text=text,
        working_dir=str(project),
        diagnostics=SimpleNamespace(),
    )
    assert expanded == text
    assert context == ""
    assert len(refs) == 1
    assert refs[0].error == f"outside working directory: {path}"
    assert refs[0].content is None


def test_missing_unicode_reference_reports_full_path(tmp_path):
    """Retain a missing Unicode filename in the reference error"""
    refs = parse_at_references(text="@несуществующий.txt", working_dir=str(tmp_path))
    assert len(refs) == 1
    assert refs[0].error == "not found: несуществующий.txt"


def test_project_keyword_and_directory_references(tmp_path):
    """Keep whole-project and quoted directory references distinct from filenames"""
    directory = tmp_path / "мои файлы"
    directory.mkdir()
    refs = parse_at_references(text='@all @"мои файлы/"', working_dir=str(tmp_path))
    assert [(ref.path_str, ref.is_dir, ref.error) for ref in refs] == [
        (".", True, None),
        ("мои файлы/", True, None),
    ]


@pytest.mark.parametrize("text", ["user@example.com", "@tool @plan @param", '@"unfinished path'])
def test_non_file_mentions_are_not_references(tmp_path, text):
    """Ignore emails, reserved tool mentions, and incomplete quoted references"""
    assert parse_at_references(text=text, working_dir=str(tmp_path)) == []
