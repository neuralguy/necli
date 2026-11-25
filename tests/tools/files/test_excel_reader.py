from __future__ import annotations

from pathlib import Path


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
