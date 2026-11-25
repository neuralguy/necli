from __future__ import annotations

from necli.core.models.provider_messages import AIMessage, AIMessageChunk, _tc_chunks_to_tool_calls


def test_chunk_add_merges_text_and_reasoning():
    """Assert chunk addition concatenates text and reasoning content"""
    first = AIMessageChunk(content="Hello ", additional_kwargs={"reasoning_content": "think "})
    second = AIMessageChunk(content="world", additional_kwargs={"reasoning_content": "more"})

    merged = first + second

    assert merged.content == "Hello world"
    assert merged.additional_kwargs["reasoning_content"] == "think more"


def test_chunk_add_takes_latest_nonempty_usage():
    """Assert chunk addition keeps the latest non-empty usage metadata"""
    first = AIMessageChunk(content="a", usage_metadata={"input_tokens": 5})
    second = AIMessageChunk(content="b", usage_metadata={"input_tokens": 9, "output_tokens": 3})

    merged = first + second

    assert merged.usage_metadata == {"input_tokens": 9, "output_tokens": 3}


def test_chunk_add_merges_tool_call_chunks_by_index():
    """Assert chunk addition merges tool call chunks by index"""
    first = AIMessageChunk(
        content="",
        tool_call_chunks=[
            {"index": 0, "id": "call_1", "name": "read", "args": '{"path": "a.py", '},
            {"index": 1, "id": "call_2", "name": "shell", "args": '{"command": "ls"}'},
        ],
    )
    second = AIMessageChunk(
        content="",
        tool_call_chunks=[{"index": 0, "id": "", "name": "", "args": '"offset": 1}'}],
    )

    merged = first + second

    assert merged.tool_call_chunks == [
        {"index": 0, "id": "call_1", "name": "read", "args": '{"path": "a.py", "offset": 1}'},
        {"index": 1, "id": "call_2", "name": "shell", "args": '{"command": "ls"}'},
    ]


def test_chunk_add_converts_merged_args_to_tool_calls():
    """Assert merged delta args parse into native tool calls"""
    first = AIMessageChunk(
        content="",
        tool_call_chunks=[
            {"index": 0, "id": "call_1", "name": "read", "args": '{"path": "f.py", '}
        ],
    )
    second = AIMessageChunk(
        content="",
        tool_call_chunks=[{"index": 0, "id": "", "name": "", "args": '"offset": 1}'}],
    )

    merged = first + second

    assert merged.tool_calls == [
        {"id": "call_1", "name": "read", "args": {"path": "f.py", "offset": 1}, "type": "tool_call"}
    ]


def test_chunk_add_preserves_invalid_json_marker():
    """Assert unrepairable args keep the invalid JSON marker"""
    first = AIMessageChunk(
        content="",
        tool_call_chunks=[
            {"index": 0, "id": "call_1", "name": "read", "args": '{"path": "f.py"'},
        ],
    )

    merged = first + AIMessageChunk(content="tail")

    args = merged.tool_calls[0]["args"]

    assert args["_invalid_json"] is True
    assert args["_raw_args"] == '{"path": "f.py"'
    assert "_parse_error" in args


def test_chunk_add_returns_assistant_message_chunk():
    """Assert chunk addition returns an AIMessageChunk that is an AIMessage"""
    merged = AIMessageChunk(content="a") + AIMessageChunk(content="b")

    assert type(merged) is AIMessageChunk
    assert isinstance(merged, AIMessage)


def test_chunk_add_merges_metadata_and_kwargs():
    """Assert chunk addition overwrites extra kwargs and merges response metadata"""
    first = AIMessageChunk(
        content="a",
        additional_kwargs={"model": "one"},
        response_metadata={"finish_reason": None},
    )
    second = AIMessageChunk(
        content="b",
        additional_kwargs={"model": "two"},
        response_metadata={"finish_reason": "stop"},
    )

    merged = first + second

    assert merged.additional_kwargs["model"] == "two"
    assert merged.response_metadata == {"finish_reason": "stop"}


def test_chunk_add_rejects_non_chunk():
    """Assert addition with a plain message returns NotImplemented"""
    first = AIMessageChunk(content="a")

    assert first.__add__(AIMessage(content="b")) is NotImplemented


def test_tc_chunks_to_tool_calls_defaults_empty_args():
    """Assert empty args convert to an empty dict"""
    calls = _tc_chunks_to_tool_calls([{"index": 0, "id": "call_1", "name": "read", "args": ""}])

    assert calls == [{"id": "call_1", "name": "read", "args": {}, "type": "tool_call"}]


def test_tc_chunks_to_tool_calls_keeps_dict_args():
    """Assert dict args pass through without re-parsing"""
    calls = _tc_chunks_to_tool_calls(
        [{"index": 0, "id": "call_1", "name": "read", "args": {"path": "f.py"}}]
    )

    assert calls[0]["args"] == {"path": "f.py"}
    assert calls[0]["type"] == "tool_call"
