import asyncio
from types import SimpleNamespace

import pytest

from necli.core.models.provider_messages import AIMessageChunk
from necli.infrastructure.providers import _retry


def test_fast_stream_coalesces_snapshots_and_flushes_before_tools(monkeypatch):
    """Buffer a burst without losing text or ordering it after tool delivery"""
    monkeypatch.setattr(target=_retry, name="time", value=SimpleNamespace(monotonic=lambda: 1.0))
    events = []
    reasoning = []

    async def source():
        """Deliver many small deltas followed by a confirmed tool"""
        yield AIMessageChunk(content="start", additional_kwargs={"reasoning_content": "think"})

        for _ in range(1000):
            yield AIMessageChunk(content="x", additional_kwargs={"reasoning_content": "r"})

        yield AIMessageChunk(content="", tool_call_chunks=[{
            "index": 0, "id": "call_1", "name": "read", "args": "{}",
        }])

    async def on_text(text):
        """Record awaited cumulative text deliveries"""
        events.append(("text", text))

    def on_tools(chunks):
        """Record tool previews and confirmations after text flushes"""
        events.append(("tool", chunks[0]["confirmed"]))

    result = asyncio.run(main=_retry.stream_with_throttle_retry(
        astream_factory=source, on_chunk=on_text, on_tool_chunk=on_tools,
        on_reasoning_chunk=reasoning.append,
    ))
    assert events == [("text", "start"), ("text", "start" + "x" * 1000), ("tool", False), ("tool", True)]
    assert reasoning == ["think", "think" + "r" * 1000]
    assert result.content == "start" + "x" * 1000
    assert result.additional_kwargs["reasoning_content"] == "think" + "r" * 1000


def test_rate_limited_stream_publishes_during_generation_and_flushes_at_eof(monkeypatch):
    """Deliver live snapshots across time intervals and preserve the final suffix"""
    clock = {"now": 1.0}
    monkeypatch.setattr(target=_retry, name="time", value=SimpleNamespace(monotonic=lambda: clock["now"]))
    texts = []

    async def source():
        """Advance the presentation clock independently of asyncio timers"""
        yield AIMessageChunk(content="a")
        clock["now"] = 1.01
        yield AIMessageChunk(content="b")
        clock["now"] = 1.06
        yield AIMessageChunk(content="c")
        clock["now"] = 1.07
        yield AIMessageChunk(content="d")

    result = asyncio.run(main=_retry.stream_with_throttle_retry(
        astream_factory=source, on_chunk=texts.append,
    ))
    assert texts == ["a", "abc", "abcd"]
    assert result.content == "abcd"


def test_cancellation_flushes_pending_text_and_reasoning(monkeypatch):
    """Retain buffered partial output when the request is cancelled"""
    monkeypatch.setattr(target=_retry, name="time", value=SimpleNamespace(monotonic=lambda: 1.0))
    texts = []
    reasoning = []

    async def source():
        """Cancel after delivering text that has not reached the snapshot interval"""
        yield AIMessageChunk(content="hello", additional_kwargs={"reasoning_content": "think"})
        yield AIMessageChunk(content=" world", additional_kwargs={"reasoning_content": " more"})
        raise asyncio.CancelledError()

    with pytest.raises(expected_exception=asyncio.CancelledError):
        asyncio.run(main=_retry.stream_with_throttle_retry(
            astream_factory=source, on_chunk=texts.append, on_reasoning_chunk=reasoning.append,
        ))

    assert texts == ["hello", "hello world"]
    assert reasoning == ["think", "think more"]


def test_failure_flushes_pending_text_without_replaying_shorter_retry(monkeypatch):
    """Preserve pending partial output and suppress rollback on a shorter retry"""
    monkeypatch.setattr(target=_retry, name="time", value=SimpleNamespace(monotonic=lambda: 1.0))
    monkeypatch.setattr(target=_retry, name="_backoff_delay", value=lambda attempt, exc: 0.0)
    texts = []
    attempts = []

    async def source():
        """Fail after buffered text and complete a shorter replacement response"""
        attempts.append(1)
        yield AIMessageChunk(content="a")

        if len(attempts) == 1:
            yield AIMessageChunk(content="b")
            raise RuntimeError("connection lost")

    result = asyncio.run(main=_retry.stream_with_throttle_retry(
        astream_factory=source, on_chunk=texts.append,
    ))
    assert texts == ["a", "ab"]
    assert result.content == "a"
    assert len(attempts) == 2
