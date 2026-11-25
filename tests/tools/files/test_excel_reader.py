from __future__ import annotations

from pathlib import Path


def test_read_recommends_conversion_for_unsupported_excel_formats(tmp_path: Path) -> None:
    """Return supported formats and a conversion hint for unsupported Excel workbooks"""
    from necli.application.workspace_context import use_working_dir
    from necli.core.models.tools import ToolCall
    from necli.infrastructure.tools.files.read import TOOL

    with use_working_dir(path=str(tmp_path)):
        for suffix in (".xls", ".xlsb"):
            path = tmp_path / f"unsupported{suffix}"
            path.write_bytes(b"not text")
            result = TOOL.handler(
                call=ToolCall(
                    command="read",
                    tool_name="read",
                    args={"path": path.name, "offset": 1, "limit": 1000},
                )
            )
            assert result.status == "error"
            error, formats, _ = result.output.splitlines()
            assert error == f"Unknown file format: {suffix}. Excel format {suffix} is not supported. To convert the file, use .xlsx"
            assert {".xlsm", ".xlsx"} <= set(formats.removeprefix("Supported file formats: ").split(", "))


def test_read_extracts_cells_from_xlsx_and_xlsm_workbooks(tmp_path: Path) -> None:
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
