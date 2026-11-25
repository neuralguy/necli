from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.messages import build_structured_tool_results, prepare_tool_result
from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.history_mapper import build_native_tool_messages
from necli.application.sessions.transcript import deserialize_tool_result, serialize_tool_result
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.interfaces.cli.ui.agent.tool_renderer import format_tool_tokens


@pytest.mark.parametrize("name,full_content", [("grep", False), ("read", False), ("tasks", True)])
def test_tool_input_counts_model_output_and_preserves_complete_result(name, full_content):
    """Count the prepared payload across model mapping and persisted replay"""
    output = "complete result line\n" * 4000
    call = ToolCall(command=name, tool_name=name, id="call-1")
    result = ToolResult(name=name, status="ok", output=output, full_content=full_content)
    cache = ResultCache()
    prepare_tool_result(result=result, result_cache=cache)
    prepared = result.model_output
    structured = build_structured_tool_results(
        results=[result], calls=[call], round_index=1,
        context=AgentContext(result_cache=cache, tool_catalog=SimpleNamespace(get=lambda **kwargs: None)),
    )
    messages = build_native_tool_messages(
        pending_calls=[{"name": name, "id": call.id}], tool_results=structured,
    )
    assert structured[0]["output"] == prepared
    assert messages[0].content == f"$ {name}\n{prepared}".rstrip()
    assert result.output == output
    assert structured[0]["execution_record"]["result"]["output"] == output

    if name == "grep":
        assert len(prepared) < len(output)
        assert "expand via call expand_tool_result" in prepared
    else:
        assert prepared == output

    restored = deserialize_tool_result(d=serialize_tool_result(result=result))
    assert restored.output == output
    assert restored.model_output == prepared
    counter = Mock()
    counter.count.return_value = 12
    ui = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: key))
    format_tool_tokens(call=call, result=restored, token_counter=counter, ui=ui)
    assert counter.count.call_args_list[0].kwargs == {"text": prepared}


@pytest.mark.parametrize("status,exit_code", [("ok", 0), ("error", 1)])
def test_worker_input_counts_native_truncated_payload(status, exit_code):
    """Keep worker truncation and error prefixes in the counted model payload"""
    output = "worker output\n" * 4000
    result = ToolResult(name="shell", status=status, exit_code=exit_code, output=output)
    runner = SimpleNamespace(messages=[])
    _ApiSubagentRunner._prepare_tool_result(self=runner, result=result)
    prepared = result.model_output
    _ApiSubagentRunner._append_tool_results_native(
        self=runner, tool_calls=[{"name": "shell", "id": "worker-call"}], results=[result],
    )
    assert runner.messages[0].content == prepared
    assert len(prepared) < len(output)
    assert result.output == output

    if status == "error":
        assert prepared.startswith("[error exit=1]\n")

    restored = deserialize_tool_result(d=serialize_tool_result(result=result))
    counter = Mock()
    counter.count.return_value = 12
    ui = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: key))
    format_tool_tokens(call=None, result=restored, token_counter=counter, ui=ui)
    assert counter.count.call_args_list[0].kwargs == {"text": prepared}
