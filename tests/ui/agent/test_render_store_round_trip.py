from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent.render_store import (
    RenderStore,
    deserialize_tool_call,
    deserialize_tool_result,
)


def test_scan_and_incomplete_calls_round_trip_using_core_tool_models():
    call = ToolCall(
        command="cat file.txt", tool_name="read", args={"path": "file.txt"}, id="call-1"
    )
    result = ToolResult(name="read", status="ok", output="content", source_call_id="call-1")
    store = RenderStore()
    store.add_scan_group(pairs=[(call, result)])
    store.add_command_only(call=call, subtitle="pending")
    recovered = RenderStore.from_dict(d=store.to_dict())
    entry = recovered.items[0].payload["pairs"][0]
    call_data, result_data = entry["call"], entry["result"]
    assert deserialize_tool_call(d=call_data) == call
    assert deserialize_tool_result(d=result_data).source_call_id == "call-1"
    assert deserialize_tool_call(d=recovered.items[1].payload["call"]) == call
    assert recovered.items[1].payload["subtitle"] == "pending"
