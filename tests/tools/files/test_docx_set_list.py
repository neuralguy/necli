import json
from pathlib import Path

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.docx_tool import TOOL as DOCX_TOOL


def _call(tool: str, args: dict) -> ToolCall:
    """Build a docx invocation with its native arguments"""
    return ToolCall(command=tool, tool_name=tool, args=args)


def _inspect_block(path: Path, target: str) -> dict:
    """Return the public JSON representation of one document block"""
    result = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "inspect",
                "path": str(path),
                "target": target,
                "includeRaw": False,
                "includeMedia": False,
            },
        )
    )
    assert result.status == "ok"

    return json.loads(result.output)["blocks"][0]


def test_set_list_string_switches_kind_and_preserves_nesting(tmp_path: Path) -> None:
    """A friendly list kind string re-targets an existing numbering definition"""
    output = tmp_path / "document.docx"
    created = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "create",
                "path": str(output),
                "blocks": [
                    {"type": "li", "list": "bullet", "level": 1, "text": "Nested bullet"},
                    {"type": "li", "list": "ordered", "text": "Ordered sibling"},
                ],
            },
        )
    )
    assert created.status == "ok"

    edited = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "edit",
                "path": str(output),
                "ops": [{"op": "set", "target": "b0", "list": "ordered"}],
            },
        )
    )
    assert edited.status == "ok"

    switched = _inspect_block(path=output, target="b0")
    sibling = _inspect_block(path=output, target="b1")
    assert switched["list"]["kind"] == "ordered"
    assert switched["list"]["numId"] == sibling["list"]["numId"]
    assert switched["list"]["ilvl"] == 1


def test_set_list_object_overrides_kind_and_level(tmp_path: Path) -> None:
    """An advanced list object controls the numbering kind and nesting level"""
    output = tmp_path / "document.docx"
    created = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "create",
                "path": str(output),
                "blocks": [{"type": "li", "list": "bullet", "text": "Bullet"}],
            },
        )
    )
    assert created.status == "ok"

    edited = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "edit",
                "path": str(output),
                "ops": [{"op": "set", "target": "b0", "list": {"kind": "ordered", "ilvl": 2}}],
            },
        )
    )
    assert edited.status == "ok"

    switched = _inspect_block(path=output, target="b0")
    assert switched["list"]["kind"] == "ordered"
    assert switched["list"]["ilvl"] == 2


def test_set_list_rejects_unsupported_value_type(tmp_path: Path) -> None:
    """A list value that is neither a string nor an object fails loudly"""
    output = tmp_path / "document.docx"
    created = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "create",
                "path": str(output),
                "blocks": [{"type": "li", "list": "bullet", "text": "Bullet"}],
            },
        )
    )
    assert created.status == "ok"

    rejected = DOCX_TOOL.handler(
        call=_call(
            "docx",
            {
                "action": "edit",
                "path": str(output),
                "ops": [{"op": "set", "target": "b0", "list": 7}],
            },
        )
    )
    assert rejected.status == "error"
    assert (
        rejected.output
        == "DOCX error: list must be a bullet or ordered string or a {kind, numId, ilvl} object, got int"
    )
