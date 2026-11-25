from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_file_reader_is_usable_without_office_extra(tmp_path: Path) -> None:
    """No PDF/Excel parser may be imported by read tool initialization."""
    script = """
import importlib
import sys
from pathlib import Path

for name in ("openpyxl", "pymupdf", "pdfplumber", "pylatexenc"):
    sys.modules[name] = None

reader = importlib.import_module("necli.infrastructure.tools.files.read")
root = Path.cwd()
(root / "basic.txt").write_text("hello\\n", encoding="utf-8")
(root / "basic.csv").write_text("name,score\\nAlice,3\\n", encoding="utf-8")
for filename in ("basic.txt", "basic.csv"):
    result = reader._read_file_content(path=root / filename, offset=1, limit=20, command="read")
    assert result.status == "ok", result.output
    assert "Alice" in result.output if filename.endswith(".csv") else "hello" in result.output

for name, text in (("missing.xlsx", "Excel reading requires the optional 'office' extra"),
                   ("missing.pdf", "PDF reading requires the optional 'office' extra")):
    path = root / name
    path.write_bytes(b"placeholder")
    result = reader._read_file_content(path=path, offset=1, limit=20, command="read")
    assert result.status == "error"
    assert text in result.output, result.output
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            "PATH": str(Path(sys.executable).parent),
            "PYTHONPATH": str(Path(__file__).resolve().parents[3] / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        text=True,
        capture_output=True,
        timeout=25,
    )
    assert result.returncode == 0, result.stderr


def test_read_handler_rejects_legacy_excel_formats_without_openpyxl(tmp_path: Path, monkeypatch) -> None:
    """Unsupported Excel formats fail clearly without invoking the xlsx parser."""
    from necli.application.workspace_context import use_working_dir
    from necli.core.models.tools import ToolCall
    from necli.infrastructure.tools.files import read as reader

    def unexpected_parser(*args, **kwargs):
        raise AssertionError("openpyxl must not be called for unsupported formats")

    monkeypatch.setattr(reader, "load_workbook", unexpected_parser)
    with use_working_dir(path=str(tmp_path)):
        for suffix in (".xls", ".xlsb"):
            path = tmp_path / f"unsupported{suffix}"
            path.write_bytes(b"not text")
            result = reader.TOOL.handler(
                call=ToolCall(
                    command="read",
                    tool_name="read",
                    args={"path": path.name, "offset": 1, "limit": 1000},
                )
            )
            assert result.status == "error"
            assert "not supported" in result.output
            assert "convert" in result.output and ".xlsx" in result.output


def test_installed_excel_parser_still_reads_workbooks(tmp_path: Path) -> None:
    """Delayed import must not break actual openpyxl-backed file handling."""
    from openpyxl import Workbook

    from necli.application.workspace_context import use_working_dir
    from necli.core.models.tools import ToolCall
    from necli.infrastructure.tools.files.read import TOOL

    path = tmp_path / "workbook.xlsx"
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["Column", "Value"])
    worksheet.append(["answer", 42])
    workbook.save(path)
    with use_working_dir(path=str(tmp_path)):
        result = TOOL.handler(
            call=ToolCall(command="read", tool_name="read", args={"path": path.name, "offset": 1, "limit": 1000})
        )
    assert result.status == "ok", result.output
    assert "answer | 42" in result.output

    macro_enabled_path = tmp_path / "workbook.xlsm"
    macro_enabled_workbook = Workbook()
    macro_enabled_workbook.active.append(["answer", 42])
    macro_enabled_workbook.save(macro_enabled_path)
    with use_working_dir(path=str(tmp_path)):
        macro_enabled_result = TOOL.handler(
            call=ToolCall(
                command="read", tool_name="read", args={"path": macro_enabled_path.name, "offset": 1, "limit": 1000}
            )
        )
    assert macro_enabled_result.status == "ok", macro_enabled_result.output
    assert "answer | 42" in macro_enabled_result.output
