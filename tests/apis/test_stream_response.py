from __future__ import annotations

from necli.infrastructure.providers.stream_response import (
    finalize_anthropic_stream,
    finalize_openai_chat_stream,
)

def test_openai_text_concatenation() -> None:
    """Asserts streamed text deltas concatenate into one message"""
    events = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "Hel"}}]},
        {"choices": [{"index": 0, "delta": {"content": "lo"}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]

    final = finalize_openai_chat_stream(events=events)

    assert final["choices"][0]["message"]["content"] == "Hello"
    assert final["choices"][0]["finish_reason"] == "stop"


def test_openai_usage_mapping() -> None:
    """Asserts the final usage object replaces chunk-level usage"""
    events = [
        {"choices": [{"index": 0, "delta": {"content": "a"}}]},
        {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
        {"usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]

    final = finalize_openai_chat_stream(events=events)

    assert final["usage"] == {
        "prompt_tokens": 9,
        "completion_tokens": 4,
        "total_tokens": 13,
    }


def test_openai_tool_call_deltas_assemble_function_arguments() -> None:
    """Asserts tool call deltas assemble into final tool_calls"""
    events = [
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "shell", "arguments": ""},
                            }
                        ]
                    },
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [{"index": 0, "function": {"arguments": '{"command"'}}]
                    },
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": ': "ls"}'}}]},
                }
            ]
        },
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ]

    final = finalize_openai_chat_stream(events=events)

    message = final["choices"][0]["message"]

    assert message["tool_calls"] == [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "shell", "arguments": '{"command": "ls"}'},
        }
    ]
    assert "index" not in message["tool_calls"][0]
    assert final["choices"][0]["finish_reason"] == "tool_calls"


def test_openai_chunk_object_becomes_completion_object() -> None:
    """Asserts the chunk object name converts to the final response name"""
    events = [
        {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}}]},
    ]

    final = finalize_openai_chat_stream(events=events)

    assert final["object"] == "chat.completion"


def test_openai_error_short_circuit() -> None:
    """Asserts an error event returns an error payload"""
    events = [
        {"choices": [{"index": 0, "delta": {"content": "partial"}}]},
        {"error": {"message": "overloaded", "type": "server_error"}},
    ]

    final = finalize_openai_chat_stream(events=events)

    assert final == {"error": {"message": "overloaded", "type": "server_error"}}


def test_openai_last_finish_reason_wins() -> None:
    """Asserts the last finish_reason survives finalization"""
    events = [
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]

    final = finalize_openai_chat_stream(events=events)

    assert final["choices"][0]["finish_reason"] == "stop"


def test_openai_reasoning_concatenation() -> None:
    """Asserts reasoning deltas concatenate like text"""
    events = [
        {"choices": [{"index": 0, "delta": {"reasoning_content": "thin"}}]},
        {"choices": [{"index": 0, "delta": {"reasoning_content": "king"}}]},
    ]

    final = finalize_openai_chat_stream(events=events)

    assert final["choices"][0]["message"]["reasoning_content"] == "thinking"


def test_anthropic_text_blocks() -> None:
    """Asserts text deltas assemble into ordered content blocks"""
    events = [
        {
            "type": "message_start",
            "message": {"id": "msg_1", "model": "claude", "usage": {}},
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi "}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "there"},
        },
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "text", "text": ""},
        },
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "!"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
    ]

    final = finalize_anthropic_stream(events=events)

    assert final["type"] == "message"
    assert final["id"] == "msg_1"
    assert final["content"] == [{"type": "text", "text": "Hi there"}, {"type": "text", "text": "!"}]
    assert final["stop_reason"] == "end_turn"


def test_anthropic_tool_use_json_deltas_parse_into_input() -> None:
    """Asserts partial JSON deltas parse into tool_use input"""
    events = [
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "tool_use", "id": "t1", "name": "shell", "input": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"comma'},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": 'nd": "ls"}'},
        },
    ]

    final = finalize_anthropic_stream(events=events)

    assert final["content"] == [
        {"type": "tool_use", "id": "t1", "name": "shell", "input": {"command": "ls"}}
    ]


def test_anthropic_usage_mapping() -> None:
    """Asserts message_start and message_delta usage merge"""
    events = [
        {
            "type": "message_start",
            "message": {"usage": {"input_tokens": 10, "output_tokens": 0}},
        },
        {
            "type": "message_delta",
            "delta": {},
            "usage": {"output_tokens": 25, "input_tokens": 10},
        },
    ]

    final = finalize_anthropic_stream(events=events)

    assert final["usage"] == {"input_tokens": 10, "output_tokens": 25}


def test_anthropic_error_short_circuit() -> None:
    """Asserts an error event returns a typed error payload"""
    events = [
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "x"}},
        {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}},
    ]

    final = finalize_anthropic_stream(events=events)

    assert final == {
        "type": "error",
        "error": {"type": "overloaded_error", "message": "busy"},
    }


def test_anthropic_message_start_metadata() -> None:
    """Asserts message_start fields survive finalization"""
    events = [
        {
            "type": "message_start",
            "message": {"id": "msg_9", "role": "assistant", "model": "claude-x"},
        },
    ]

    final = finalize_anthropic_stream(events=events)

    assert final["id"] == "msg_9"
    assert final["model"] == "claude-x"
    assert final["role"] == "assistant"


def test_anthropic_thinking_and_signature() -> None:
    """Asserts thinking and signature deltas land in blocks"""
    events = [
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "hmm"},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "signature_delta", "signature": "sig1"},
        },
    ]

    final = finalize_anthropic_stream(events=events)

    assert final["content"] == [{"type": "thinking", "thinking": "hmm", "signature": "sig1"}]
