from pathlib import Path

from necli.core.models.effects import ArtifactRef, ResourceEffect, ToolMetrics
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent.render_store import RenderStore, deserialize_tool_result


def test_render_store_round_trips_structured_result_fields() -> None:
    """Preserve structured result metadata through replay storage"""
    result = ToolResult(
        name="unknown_registered_tool",
        status="ok",
        output="render text",
        image_path=Path("image.png"),
        image_paths=[Path("one.png"), Path("two.png")],
        result_kind="file_change",
        data={"path": "file.txt", "changed_lines": 3},
        effects=(ResourceEffect(kind="modify", resource="file.txt"),),
        artifacts=(ArtifactRef(kind="image", path="image.png"),),
        metrics=ToolMetrics(elapsed=1.25, retries=2),
    )
    store = RenderStore()
    store.add_tool(
        call=ToolCall(command="", tool_name="unknown_registered_tool"),
        result=result,
    )

    restored = RenderStore.from_dict(d=store.to_dict())
    restored_result = deserialize_tool_result(d=restored.items[0].payload["result"])

    assert restored_result.result_kind == "file_change"
    assert restored_result.data == {"path": "file.txt", "changed_lines": 3}
    assert restored_result.effects == result.effects
    assert restored_result.artifacts == result.artifacts
    assert restored_result.metrics == result.metrics
    assert restored_result.image_path == Path("image.png")
    assert restored_result.image_paths == [Path("one.png"), Path("two.png")]
