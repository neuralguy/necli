import os
import subprocess
from pathlib import Path

from necli.infrastructure.git import _run


def test_git_text_output_is_utf8_under_c_locale(tmp_path: Path) -> None:
    """Git textual output stays Unicode-decoded regardless of the active locale."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True)
    (tmp_path / "café.txt").write_text("content\n", encoding="utf-8")
    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    subprocess.run(["git", "add", "--", "café.txt"], cwd=tmp_path, env=env, check=True)
    subprocess.run(["git", "commit", "-qm", "café commit"], cwd=tmp_path, env=env, check=True)

    output = _run("log", "-1", "--format=%s", workdir=str(tmp_path))
    assert output == "café commit\n"


def test_git_binary_output_remains_bytes_with_nul_delimiters(tmp_path: Path) -> None:
    """Binary Git output and its NUL path separators remain untouched."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "café.txt").write_text("content\n", encoding="utf-8")
    output = _run("status", "--porcelain", "-z", workdir=str(tmp_path), text=False)
    assert isinstance(output, bytes)
    assert output.endswith("café.txt\0".encode())
