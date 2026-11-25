from pathlib import Path

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.docx_tool import TOOL as DOCX_TOOL
from necli.infrastructure.tools.files.pptx_tool import TOOL as PPTX_TOOL


def _call(tool: str, args: dict) -> ToolCall:
    """Build an office invocation with its native arguments"""
    return ToolCall(command=tool, tool_name=tool, args=args)


def test_docx_create_inspect_edit_effects(tmp_path: Path) -> None:
    """Exercise DOCX creation, reading, editing, and failure"""
    output = tmp_path / "document.docx"
    created = DOCX_TOOL.handler(
        call=_call("docx", {"action": "create", "path": str(output), "blocks": ["First"]})
    )
    assert created.status == "ok"
    assert created.effects[0].kind == "create"
    assert created.artifacts[0].path == str(output)
    inspected = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {"action": "inspect", "path": str(output), "includeRaw": False, "includeMedia": False},
        )
    )
    assert inspected.status == "ok"
    assert inspected.effects[0].kind == "read"
    edited = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "edit",
                "path": str(output),
                "ops": [{"op": "insert", "where": "end", "blocks": ["Second"]}],
            },
        )
    )
    assert edited.status == "ok"
    assert edited.effects[0].kind == "modify"
    failed = DOCX_TOOL.handler(
        call=_call("docx", {"action": "inspect", "path": str(tmp_path / "missing.docx")})
    )
    assert failed.status == "error"
    assert failed.effects == ()


def test_pptx_create_inspect_edit_render_effects(tmp_path: Path) -> None:
    """Exercise PPTX creation, reading, editing, rendering, and failure"""
    output = tmp_path / "presentation.pptx"
    created = PPTX_TOOL.handler(
        call=_call("pptx", {"action": "create", "path": str(output), "overwrite": True})
    )
    assert created.status == "ok"
    assert created.effects[0].kind == "create"
    replaced = PPTX_TOOL.handler(
        call=_call("pptx", {"action": "create", "path": str(output), "overwrite": True})
    )
    assert replaced.status == "ok"
    assert replaced.effects[0].kind == "modify"
    inspected = PPTX_TOOL.handler(
        call=_call(
            "pptx",
            {"action": "inspect", "path": str(output), "includeXml": False, "fullModel": False},
        )
    )
    assert inspected.status == "ok"
    assert inspected.effects[0].kind == "read"
    edited = PPTX_TOOL.handler(
        call=_call(
            "pptx",
            {
                "action": "edit",
                "path": str(output),
                "operations": [{"op": "insert_blank_slide", "slide_index": 1}],
                "atomic": True,
            },
        )
    )
    assert edited.status == "ok"
    assert edited.effects[0].kind == "modify"
    rendered_path = tmp_path / "render.svg"
    rendered = PPTX_TOOL.handler(
        call=_call(
            "pptx",
            {
                "action": "render",
                "path": str(output),
                "slide": 0,
                "format": "svg",
                "out": str(rendered_path),
            },
        )
    )
    assert rendered.status == "ok"
    assert rendered.effects[0].resource == str(rendered_path)
    assert rendered.effects[0].kind == "create"
    assert rendered_path.is_file()
    rendered_again = PPTX_TOOL.handler(
        call=_call(
            "pptx",
            {
                "action": "render",
                "path": str(output),
                "slide": 0,
                "format": "svg",
                "out": str(rendered_path),
            },
        )
    )
    assert rendered_again.status == "ok"
    assert rendered_again.effects[0].kind == "modify"
    failed = PPTX_TOOL.handler(
        call=_call(
            "pptx",
            {
                "action": "inspect",
                "path": str(tmp_path / "missing.pptx"),
                "includeXml": False,
                "fullModel": False,
            },
        )
    )
    assert failed.status == "error"
    assert failed.effects == ()
