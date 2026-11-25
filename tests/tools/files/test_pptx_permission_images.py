import base64
from pathlib import Path

from necli.application.workspace_context import use_working_dir
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.pptx_tool import TOOL, assess_permission


def _call(*, args: dict) -> ToolCall:
    """Build a PPTX tool call from its argument payload."""
    return ToolCall(command="pptx", tool_name="pptx", args=args)


def test_pptx_image_permissions_and_create_edit_operations(*, tmp_path: Path) -> None:
    """Check image resource classification and actual PPTX image handling."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    image = workspace / "image.png"
    image.write_bytes(
        base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/8ioAAAAASUVORK5CYII=")
    )
    external_image = tmp_path / "external.png"
    external_image.write_bytes(b"image")
    deck = workspace / "deck.pptx"
    base = {"action": "edit", "path": str(deck)}

    with use_working_dir(path=str(workspace)):
        request = assess_permission(
            call=_call(
                args={
                    **base,
                    "operations": [
                        {"op": "add_picture", "slide_index": 0, "image_path": str(external_image)}
                    ],
                }
            )
        )
        assert request.risk.level == "destructive"
        assert request.resources == (str(deck), str(external_image))

        local = assess_permission(
            call=_call(
                args={
                    **base,
                    "operations": [{"op": "add_picture", "slide_index": 0, "image_path": "image.png"}],
                }
            )
        )
        assert local.risk.level == "tool"
        assert local.resources == (str(deck), "image.png")

        simple = assess_permission(call=_call(args=base))
        assert simple.risk.level == "tool"
        assert simple.resources == (str(deck),)

        with_output = assess_permission(call=_call(args={**base, "out": "copy.pptx"}))
        assert with_output.resources == (str(deck), "copy.pptx")

        created = TOOL.handler(
            call=_call(
                args={
                    "action": "create",
                    "path": "deck.pptx",
                    "overwrite": True,
                    "operations": [
                        {"op": "add_picture", "slide_index": 0, "image_path": "image.png"}
                    ],
                }
            )
        )
        assert created.status == "ok"
        assert deck.is_file()

        edited = TOOL.handler(
            call=_call(
                args={
                    "action": "edit",
                    "path": "deck.pptx",
                    "atomic": True,
                    "operations": [
                        {"op": "add_picture", "slide_index": 0, "image_path": "image.png"}
                    ],
                }
            )
        )
        assert edited.status == "ok", edited.output
