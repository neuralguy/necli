from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.plan import TOOL as PLAN_TOOL
from necli.infrastructure.tools.runtime.expand_result import execute_expand_tool_result
from necli.infrastructure.tools.runtime.result_cache import ResultCache


def test_expand_result_reports_cache_read_effect(monkeypatch):
    """Check a successful cache lookup records only a logical cache read"""
    cache = ResultCache()
    result_call = ToolCall(
        command="expand", tool_name="expand_tool_result", args={"id": cache.store(text="full text")}
    )

    result = execute_expand_tool_result(call=result_call, cache=cache)

    assert result.output == "full text"
    assert len(result.effects) == 1
    assert result.effects[0].kind == "read"
    assert result.effects[0].metadata["resource_type"] == "cache"


def test_plan_tool_no_op_has_no_write_effect():
    """Check a plan command without an active context has no recorded write"""
    result = PLAN_TOOL.handler(
        call=ToolCall(command="plan", tool_name="plan", args={"action": "update"})
    )

    assert result.status == "error"
    assert not result.effects
