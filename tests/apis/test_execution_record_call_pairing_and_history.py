from __future__ import annotations

from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.messages import build_structured_tool_results
from necli.application.conversation import ApiSession
from necli.application.history_mapper import build_native_tool_messages, restore_api_session_history
from necli.application.sessions.session import Session as SessionAggregate
from necli.core.models.effects import ResourceEffect
from necli.core.models.provider_messages import ToolMessage
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.tools.runtime.result_cache import ResultCache

Session = partial(
    SessionAggregate,
    pricing=ModelPricingCatalog(),
    token_counter=SimpleNamespace(count=lambda *, text, model="": len(text.split())),
)


def _tool_context() -> AgentContext:
    """Provide isolated, explicit tool collaborators to the structured-result projector"""
    return AgentContext(
        result_cache=ResultCache(),
        tool_catalog=SimpleNamespace(get=lambda **kwargs: None),
    )


def test_structured_results_pair_reordered_calls():
    """Pair results with actual calls despite result reordering"""
    calls = [
        ToolCall(command="read one", tool_name="read", args={"path": "one"}, id="call-1"),
        ToolCall(command="read two", tool_name="read", args={"path": "two"}, id="call-2"),
    ]
    results = [
        ToolResult(
            name="read",
            status="ok",
            output="second",
            command="read two",
            effects=(ResourceEffect(kind="read", resource="two", start=4, end=5),),
        ),
        ToolResult(
            name="read",
            status="error",
            output="first partial",
            command="read one",
            effects=(ResourceEffect(kind="modify", resource="one"),),
        ),
    ]

    structured = build_structured_tool_results(
        results, calls=calls, round_index=3, context=_tool_context()
    )

    assert [item["execution_record"]["call"]["id"] for item in structured] == ["call-2", "call-1"]
    assert structured[1]["execution_record"]["result"]["effects"][0]["resource"] == "one"
    assert "execution_record" not in structured[0]["output"]


def test_live_and_restored_tool_messages_keep_execution_records(tmp_path: Path):
    """Preserve internal records across live and restored histories"""
    record = {
        "call": {"command": "read", "tool_name": "read", "args": {"path": "f.py"}, "id": "call-1"},
        "result": {
            "name": "read",
            "status": "ok",
            "output": "complete result",
            "exit_code": 0,
            "command": "read",
            "image_path": None,
            "image_paths": None,
            "elapsed": 0.0,
            "full_content": False,
            "fatal": False,
            "line_starts": None,
            "patch_changes": None,
            "result_kind": "text",
            "data": {},
            "effects": [{"kind": "read", "resource": "f.py", "start": 1, "end": 2, "metadata": {}}],
            "artifacts": [],
            "metrics": {"elapsed": 0.0, "retries": 0},
        },
        "round_index": 1,
        "retention": "normal",
    }
    live = ToolMessage(
        content="$ read\ncomplete result",
        tool_call_id="call-1",
        name="read",
        additional_kwargs={"execution_record": record},
    )

    assert live.additional_kwargs["execution_record"] == record

    session = Session(working_dir=str(tmp_path))
    session.add_user_message(content="read file")
    session.add_assistant_message(content="reading")
    session.add_tool_call_message(content='[{"name":"read","args":{"path":"f.py"},"id":"call-1"}]')
    session.add_tool_result(
        content="$ read\ncomplete result",
        tool_results=[
            {
                "name": "read",
                "command": "read",
                "output": "complete result",
                "execution_record": record,
            }
        ],
    )
    api_session = ApiSession(provider_id="test", model_id="test", gateway=SimpleNamespace())
    restore_api_session_history(session=session, api_session=api_session)

    restored = [message for message in api_session.messages if isinstance(message, ToolMessage)]
    assert restored[0].additional_kwargs["execution_record"] == record
    assert "execution_record" not in restored[0].content


def test_same_name_result_requires_unambiguous_call():
    """Reject unrelated same-name results instead of fabricating canonical associations"""
    calls = [
        ToolCall(command="first", tool_name="read", id="first-id"),
        ToolCall(command="second", tool_name="read", id="second-id"),
    ]
    result = ToolResult(name="read", status="ok", output="value", command="unrelated")

    with pytest.raises(expected_exception=ValueError, match="unambiguous"):
        build_structured_tool_results(
            results=[result], calls=calls, round_index=1, context=_tool_context()
        )

    result.source_call_id = "second-id"
    structured = build_structured_tool_results(
        results=[result], calls=calls, round_index=1, context=_tool_context()
    )
    assert structured[0]["execution_record"]["call"]["id"] == "second-id"


@pytest.mark.parametrize("restored", [False, True])
def test_provider_history_pairs_reordered_same_name_results(tmp_path: Path, restored: bool) -> None:
    """Keep same-name result content and metadata attached to exact call IDs live and after restoration"""
    calls = [
        ToolCall(command="read", tool_name="read", args={"path": "one"}, id="first-id"),
        ToolCall(command="read", tool_name="read", args={"path": "two"}, id="second-id"),
    ]
    results = [
        ToolResult(
            name="read",
            status="ok",
            output="second-output",
            command="read",
            source_call_id="second-id",
        ),
        ToolResult(
            name="read",
            status="ok",
            output="first-output",
            command="read",
            source_call_id="first-id",
        ),
    ]
    structured = build_structured_tool_results(
        results=results, calls=calls, round_index=2, context=_tool_context()
    )
    pending = [{"name": call.tool_name, "args": call.args, "id": call.id} for call in calls]

    if restored:
        session = Session(working_dir=str(tmp_path))
        session.add_user_message(content="read files")
        session.add_assistant_message(content="reading")
        session.add_tool_call_message(tool_calls=pending)
        session.add_tool_result(content="second-output\n---\nfirst-output", tool_results=structured)
        api_session = ApiSession(provider_id="test", model_id="test", gateway=SimpleNamespace())
        restore_api_session_history(session=session, api_session=api_session)

        messages = [message for message in api_session.messages if isinstance(message, ToolMessage)]
    else:
        messages = build_native_tool_messages(pending_calls=pending, tool_results=structured)

    assert [message.tool_call_id for message in messages] == ["first-id", "second-id"]
    assert [message.content for message in messages] == [
        "$ read\nfirst-output",
        "$ read\nsecond-output",
    ]
    assert [
        message.additional_kwargs["execution_record"]["call"]["id"] for message in messages
    ] == ["first-id", "second-id"]
