from pathlib import Path

import pytest

from necli.application.workspace_context import resolve_path, use_working_dir
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.create_file import create_file
from necli.infrastructure.tools.files.patch import patch_file
from necli.infrastructure.tools.files.permission import assess_write_paths


@pytest.mark.parametrize(argnames="name", argvalues=[".env", ".gitignore", "nested/.env"])
def test_missing_hidden_file_keeps_exact_path(tmp_path: Path, name: str) -> None:
    """Resolve a missing hidden file without selecting its example sibling"""
    example = tmp_path / f"{name}.example"
    example.parent.mkdir(parents=True, exist_ok=True)
    example.write_text(data="example\n", encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        resolved = resolve_path(path=name)

    assert resolved == tmp_path / name


@pytest.mark.parametrize(argnames="exists", argvalues=[False, True])
def test_create_hidden_file_preserves_example(tmp_path: Path, exists: bool) -> None:
    """Create or overwrite the requested hidden file without changing its example"""
    target = tmp_path / ".env"
    example = tmp_path / ".env.example"
    example.write_text(data="TOKEN=example\n", encoding="utf-8")

    if exists:
        target.write_text(data="TOKEN=old\n", encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        result = create_file(
            call=ToolCall(
                command="create_file",
                tool_name="create_file",
                args={"path": ".env", "content": "TOKEN=new\n"},
            )
        )

    assert result.status == "ok"
    assert result.data == {"path": ".env", "line_count": 1}
    assert result.effects[0].resource == ".env"
    assert target.read_text(encoding="utf-8") == "TOKEN=new\n"
    assert example.read_text(encoding="utf-8") == "TOKEN=example\n"

    if exists:
        assert result.effects[0].kind == "modify"
    else:
        assert result.effects[0].kind == "create"


@pytest.mark.parametrize(argnames="exists", argvalues=[False, True])
def test_patch_hidden_file_never_modifies_example(tmp_path: Path, exists: bool) -> None:
    """Patch the exact hidden file or report its absence without editing a sibling"""
    target = tmp_path / ".env"
    example = tmp_path / ".env.example"
    example.write_text(data="TOKEN=old\n", encoding="utf-8")

    if exists:
        target.write_text(data="TOKEN=old\n", encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        result = patch_file(
            call=ToolCall(
                command="patch_file",
                tool_name="patch_file",
                args={
                    "path": ".env",
                    "patches": [{"find": "TOKEN=old", "replace": "TOKEN=new"}],
                },
            )
        )

    assert example.read_text(encoding="utf-8") == "TOKEN=old\n"

    if exists:
        assert result.status == "ok"
        assert target.read_text(encoding="utf-8") == "TOKEN=new\n"
    else:
        assert result.status == "error"
        assert result.output == f"File not found: {target}"
        assert not target.exists()


def test_missing_env_permission_assesses_requested_path(tmp_path: Path) -> None:
    """Keep the sensitive write risk when only an example file exists"""
    (tmp_path / ".env.example").write_text(data="TOKEN=example\n", encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        risk = assess_write_paths(paths=(".env",), facts=("Writes file content",))

    assert risk.level == "destructive"
    assert risk.facts == ("Writes file content",)


@pytest.mark.parametrize("filename", ["Report.DOCX", "REPORT.docx"])
def test_extension_inference_is_case_insensitive(tmp_path: Path, filename: str) -> None:
    """Resolve extensionless requests despite filename casing"""
    document = tmp_path / filename
    document.write_text(data="document", encoding="utf-8")
    with use_working_dir(path=str(tmp_path)):
        resolved = resolve_path(path="report", extensions=(".docx",))
    assert resolved == document


def test_classify_windows_system_and_env_paths_by_components(tmp_path: Path) -> None:
    """Recognize Windows protected components without weakening workspace guard"""
    with use_working_dir(path=str(tmp_path)):
        for path in (
            r"C:\Windows\System32\drivers\etc\hosts",
            r"C:\Program Files\Example\config.ini",
            r"C:\Users\me\project\.env",
            r"C:\Users\me\.ssh\id_rsa",
        ):
            assert assess_write_paths(paths=(path,), facts=("write",)).level == "destructive"
        assert assess_write_paths(paths=("ordinary\\.ssh\\note.txt",), facts=("write",)).level == "destructive"
        assert assess_write_paths(paths=("safe.txt",), facts=("write",)).level == "tool"


def test_visible_extensionless_file_still_resolves_by_extension(tmp_path: Path) -> None:
    """Preserve extension lookup for visible document filenames"""
    document = tmp_path / "report.docx"
    document.write_text(data="document", encoding="utf-8")
    (tmp_path / "report.csv").write_text(data="table", encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        resolved = resolve_path(path="report", extensions=(".docx",))

    assert resolved == document
