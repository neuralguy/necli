from __future__ import annotations

import asyncio

import pytest

from necli.core.models.provider_messages import AIMessage, AIMessageChunk
from necli.infrastructure.providers._retry import (
    ModelRetryAttempted,
    ModelRetryScheduled,
    StreamIdleTimeout,
    StreamIncompleteError,
    _StreamTextBuffer,
    stream_with_throttle_retry,
    with_throttle_retry,
)


@pytest.fixture
def zero_backoff(monkeypatch):
    """Remove retry waiting by patching the backoff delay to zero"""
    monkeypatch.setattr(
        "necli.infrastructure.providers._retry._backoff_delay", lambda attempt, exc: 0.0
    )


def test_with_throttle_retry_succeeds_after_failures(zero_backoff):
    """Assert a transiently failing operation retries and returns its result"""
    attempts = {"count": 0}

    async def flaky():
        """Fail twice and then succeed"""
        attempts["count"] += 1

        if attempts["count"] < 3:
            raise RuntimeError("transient")

        return AIMessage(content="ok")

    result = asyncio.run(with_throttle_retry(flaky))

    assert result.content == "ok"
    assert attempts["count"] == 3


def test_with_throttle_retry_publishes_typed_events(zero_backoff):
    """Assert retries publish scheduled and attempted typed events"""

    class Sink:
        """Collect typed retry events"""

        def __init__(self):
            """Initialize an empty event collection"""
            self.events = []

        def emit(self, *, event):
            """Record one retry event"""
            self.events.append(event)

    sink = Sink()
    attempts = {"count": 0}

    async def fail_once():
        """Fail once and then return successfully"""
        attempts["count"] += 1

        if attempts["count"] == 1:
            raise RuntimeError("transient")

        return "ok"

    assert asyncio.run(with_throttle_retry(fail_once, event_sink=sink)) == "ok"
    assert isinstance(sink.events[0], ModelRetryScheduled)
    assert isinstance(sink.events[1], ModelRetryAttempted)


def test_with_throttle_retry_reports_attempts(zero_backoff):
    """Assert every retried attempt is reported through the attempt callback"""
    reported = []

    async def failing():
        """Always fail"""
        raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        asyncio.run(
            with_throttle_retry(
                failing,
                on_retry_attempt=lambda attempt, total, exc: reported.append(attempt),
            )
        )

    assert reported == [1, 2, 3, 4, 5, 6]


def test_with_throttle_retry_exhausted_raises(zero_backoff):
    """Assert an always-failing operation raises after the final attempt"""
    attempts = {"count": 0}

    async def failing():
        """Always fail"""
        attempts["count"] += 1
        raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        asyncio.run(with_throttle_retry(failing))

    assert attempts["count"] == 7


@pytest.mark.parametrize(argnames="partial", argvalues=[False, True])
def test_stream_retry_disabled_propagates_first_failure(partial):
    """Hand the original stream failure to the caller without transport replay"""
    attempts = []
    error = RuntimeError("images are not supported")

    async def stream():
        """Fail after optional output without replaying the request"""
        attempts.append(True)

        if partial:
            yield AIMessageChunk(content="partial", response_metadata={"stream_incomplete": True})

        raise error

    with pytest.raises(expected_exception=RuntimeError) as caught:
        asyncio.run(main=stream_with_throttle_retry(
            astream_factory=stream, on_chunk=lambda text: None, retry_on_error=False,
        ))

    assert attempts == [True]

    assert caught.value is error


@pytest.mark.parametrize(argnames="tools", argvalues=[False, True])
def test_incomplete_stream_retries_when_other_retries_are_disabled(zero_backoff, tools):
    """Retry incomplete metadata responses without enabling general error retries"""
    attempts = []
    reported = []

    async def stream():
        """End the first response without confirmation and complete the second"""
        attempts.append(True)

        if len(attempts) == 1:
            if tools:
                yield AIMessageChunk(tool_call_chunks=[{"index": 0, "id": "call", "name": "read", "args": "{}"}])
            else:
                yield AIMessageChunk(content="partial")

            yield AIMessageChunk(response_metadata={"stream_incomplete": True})
            return

        yield AIMessageChunk(content="recovered", response_metadata={"stream_complete": True})

    result = asyncio.run(main=stream_with_throttle_retry(
        astream_factory=stream, on_chunk=lambda text: None, retry_on_error=False,
        on_retry_attempt=lambda attempt, total, exc: reported.append((attempt, total, str(object=exc))),
    ))
    assert result.content == "recovered"
    assert result.tool_calls == []
    assert len(attempts) == 2

    if tools:
        assert reported == [(1, 6, "API stream ended before tool confirmation")]
    else:
        assert reported == [(1, 6, "API stream ended without a terminal event")]


def test_stream_retry_recovers_after_incomplete(zero_backoff):
    """Assert an incomplete stream retries and delivers the regenerated text"""
    attempts = {"count": 0}
    texts = []

    def astream_factory():
        """Build one stream that cuts off once and then completes"""

        async def gen():
            """Deliver the scripted chunks for one attempt"""
            attempts["count"] += 1

            if attempts["count"] == 1:
                yield AIMessageChunk(content="part ")
                raise StreamIncompleteError("cut off")

            yield AIMessageChunk(content="full ")
            yield AIMessageChunk(content="answer")

        return gen()

    result = asyncio.run(stream_with_throttle_retry(astream_factory, texts.append))

    assert result.content == "full answer"
    assert attempts["count"] == 2
    assert texts == ["part ", "full answer"]


def test_stream_returns_longest_partial_when_exhausted(zero_backoff):
    """Assert exhausted incomplete retries return the longest partial response"""
    attempts = {"count": 0}

    def astream_factory():
        """Build one stream that always ends incomplete"""

        async def gen():
            """Deliver one growing partial response"""
            attempts["count"] += 1
            yield AIMessageChunk(content="x" * (100 * attempts["count"]))
            yield AIMessageChunk(
                content="",
                response_metadata={"stream_incomplete": True, "stream_eof_clean": False},
            )

        return gen()

    result = asyncio.run(stream_with_throttle_retry(astream_factory, lambda text: None))

    assert len(result.content) == 700
    assert result.response_metadata["stream_incomplete"] is True
    assert attempts["count"] == 7


def test_stream_idle_timeout_propagates_after_two_retries(zero_backoff):
    """Assert a stream that never produces chunks stops after two idle retries"""
    attempts = {"count": 0}

    def astream_factory():
        """Build one stream that fails before any chunk"""

        async def gen():
            """Raise the idle timeout without producing chunks"""
            attempts["count"] += 1
            raise StreamIdleTimeout("no chunks")
            yield AIMessageChunk(content="never")

        return gen()

    with pytest.raises(StreamIdleTimeout):
        asyncio.run(stream_with_throttle_retry(astream_factory, lambda text: None))

    assert attempts["count"] == 3


def test_hanging_stream_stops_after_idle_retry_budget(zero_backoff):
    """Assert a silent stream stops after the idle attempt budget"""
    attempts = {"count": 0}

    def astream_factory():
        """Build one stream that stays silent past the idle interval"""

        async def gen():
            """Sleep beyond the idle interval before any chunk"""
            attempts["count"] += 1
            await asyncio.sleep(5)
            yield AIMessageChunk(content="never")

        return gen()

    with pytest.raises(StreamIdleTimeout):
        asyncio.run(
            stream_with_throttle_retry(astream_factory, lambda text: None, idle_timeout=0.05)
        )

    assert attempts["count"] == 3


def test_stream_with_regular_chunks_completes_beyond_idle_interval():
    """Assert a stream whose chunk gaps stay under the idle interval is never stopped"""

    def astream_factory():
        """Build one stream whose total duration exceeds the idle interval"""

        async def gen():
            """Deliver cumulative chunks with gaps shorter than the idle interval"""
            for index in range(4):
                await asyncio.sleep(0.05)

                if index == 3:
                    yield AIMessageChunk(content="x" * (index + 1), response_metadata={"finish_reason": "stop"})
                else:
                    yield AIMessageChunk(content="x" * (index + 1))

        return gen()

    result = asyncio.run(
        stream_with_throttle_retry(astream_factory, lambda text: None, idle_timeout=0.1)
    )

    assert result.content == "xxxx"


def test_stream_reasoning_chunks_reset_idle_interval():
    """Assert reasoning-only chunk phases keep an otherwise silent stream alive"""

    def astream_factory():
        """Build one stream that reasons before its first text chunk"""

        async def gen():
            """Deliver reasoning chunks with gaps shorter than the idle interval"""
            for _ in range(3):
                await asyncio.sleep(0.05)
                yield AIMessageChunk(content="", additional_kwargs={"reasoning_content": "thinking"})

            yield AIMessageChunk(content="done", response_metadata={"finish_reason": "stop"})

        return gen()

    result = asyncio.run(
        stream_with_throttle_retry(astream_factory, lambda text: None, idle_timeout=0.1)
    )

    assert result.content == "done"


def test_stream_error_propagates_without_partial(zero_backoff):
    """Assert a stream failing without any chunk propagates after the final attempt"""
    attempts = {"count": 0}

    def astream_factory():
        """Build one stream that always fails before any chunk"""

        async def gen():
            """Raise the transport error without producing chunks"""
            attempts["count"] += 1
            raise RuntimeError("boom")
            yield AIMessageChunk(content="never")

        return gen()

    with pytest.raises(RuntimeError):
        asyncio.run(stream_with_throttle_retry(astream_factory, lambda text: None))

    assert attempts["count"] == 7


def test_stream_clean_eof_retries_until_terminal_event(zero_backoff):
    """Regenerate a clean transport EOF until the provider confirms completion"""
    attempts = {"count": 0}

    def astream_factory():
        """Build one stream ending cleanly without a terminal event"""

        async def gen():
            """Deliver an incomplete response once and then finish normally"""
            attempts["count"] += 1

            if attempts["count"] > 1:
                yield AIMessageChunk(content="complete answer", response_metadata={"stream_complete": True})
                return

            yield AIMessageChunk(content="delivered")
            yield AIMessageChunk(
                content="",
                response_metadata={"stream_incomplete": True, "stream_eof_clean": True},
            )

        return gen()

    result = asyncio.run(stream_with_throttle_retry(astream_factory, lambda text: None))

    assert result.content == "complete answer"
    assert result.response_metadata == {"stream_complete": True}
    assert attempts["count"] == 2


def test_stream_forwards_tool_and_reasoning_callbacks(zero_backoff):
    """Assert stream callbacks receive text, reasoning, and raw tool chunks"""
    texts = []
    reasoning = []
    tool_chunks = []

    def astream_factory():
        """Build one stream with reasoning and tool call chunks"""

        async def gen():
            """Deliver reasoning, text, and tool call chunks"""
            yield AIMessageChunk(content="hi", additional_kwargs={"reasoning_content": "think "})
            yield AIMessageChunk(content=" there", additional_kwargs={"reasoning_content": "more"})
            yield AIMessageChunk(
                content="",
                tool_call_chunks=[{"index": 0, "id": "call_1", "name": "read", "args": "{}"}],
                usage_metadata={"input_tokens": 5},
            )

        return gen()

    result = asyncio.run(
        stream_with_throttle_retry(
            astream_factory,
            texts.append,
            on_tool_chunk=tool_chunks.append,
            on_reasoning_chunk=reasoning.append,
        )
    )

    assert texts == ["hi", "hi there"]
    assert reasoning == ["think ", "think more"]
    assert tool_chunks == [
        [{"index": 0, "id": "call_1", "name": "read", "args": "{}", "confirmed": False, "reset": True}],
        [{"index": 0, "id": "call_1", "name": "read", "args": "{}", "confirmed": True}],
    ]
    assert result.additional_kwargs["reasoning_content"] == "think more"
    assert result.tool_calls == [{"id": "call_1", "name": "read", "args": {}, "type": "tool_call"}]
    assert result.usage_metadata == {"input_tokens": 5}


@pytest.mark.parametrize(
    "pieces,expected",
    [
        (["abc", "abcdef"], "abcdef"),
        (["abc", "abc"], "abc"),
        (["abc", "xyz"], "abcxyz"),
        (["abc", ""], "abc"),
        (["abc", "d", "abcdefgh", "!"], "abcdefgh!"),
    ],
)
def test_stream_buffer_handles_delta_and_cumulative_pieces(pieces, expected):
    """Preserve cumulative provider snapshots and ordinary deltas"""
    buffer = _StreamTextBuffer()

    for piece in pieces:
        buffer.append(piece=piece)

    assert buffer.snapshot() == expected
    assert len(buffer) == len(expected)


def test_permanent_provider_error_is_not_retried(zero_backoff):
    """Invalid API requests must fail after one attempt, not after six sleeps."""
    from necli.infrastructure.providers._retry import PermanentAPIError

    attempts = []

    async def permanent_request():
        attempts.append("call")
        raise PermanentAPIError("HTTP 422 invalid arguments")

    with pytest.raises(PermanentAPIError, match="422"):
        asyncio.run(with_throttle_retry(permanent_request))
    assert attempts == ["call"]

    def permanent_stream():
        async def gen():
            attempts.append("stream")
            raise PermanentAPIError("HTTP 401 invalid token")
            yield AIMessageChunk(content="unreachable")

        return gen()

    with pytest.raises(PermanentAPIError, match="401"):
        asyncio.run(stream_with_throttle_retry(permanent_stream, lambda _: None))
    assert attempts == ["call", "stream"]
