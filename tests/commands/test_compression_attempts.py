import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.interfaces.cli.commands import activity_display, maintenance_tasks, slash_handler


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["summary", "", RuntimeError("unavailable")])
@pytest.mark.parametrize("automatic", [False, True])
async def test_compression_attempts_preserve_history_until_success(monkeypatch, result, automatic):
    """Exercise terminal attempt display and unchanged history on exhausted retries"""
    outputs = []
    labels = []
    if isinstance(result, Exception):
        generate = AsyncMock(side_effect=[RuntimeError("first"), RuntimeError("second"), result])
    else:
        generate = AsyncMock(side_effect=[RuntimeError("first"), RuntimeError("second"), (result, "model")])
    save = AsyncMock()
    session = SimpleNamespace(
        id="session", message_count=5, latest_compression=None,
        active_messages=["original"], messages=["original"], compression_round_count=0,
    )
    state = SimpleNamespace(
        session=session, agent_run=object(), pending_context="original context", msg_num=5,
        frontend_maintenance=SimpleNamespace(generate_compression=generate),
        frontend_sessions=SimpleNamespace(compress=save),
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        agent_queue=SimpleNamespace(busy=True), _round_compress_rounds=5,
        _round_compress_pending=None, _round_compress_task=None,
    )
    monkeypatch.setattr(maintenance_tasks, "_static", lambda **kwargs: outputs.append(kwargs["renderable"]))
    monkeypatch.setattr(maintenance_tasks, "tr", lambda **kwargs: kwargs["key"])
    monkeypatch.setattr(slash_handler, "_tr", lambda state, key: key)
    monkeypatch.setattr(slash_handler, "_print", lambda state, renderable: outputs.append(renderable))
    monkeypatch.setattr(slash_handler, "t", lambda *, role: "red")
    monkeypatch.setattr(slash_handler, "_busy", lambda **kwargs: labels.append(kwargs["label"]) or nullcontext())
    monkeypatch.setattr(maintenance_tasks, "_busy", lambda **kwargs: labels.append(kwargs["label"]) or nullcontext())
    monkeypatch.setattr(slash_handler, "print_compressed_marker", lambda **kwargs: 1.0)
    monkeypatch.setattr(slash_handler.CompressionService, "build_compress_text", lambda self: "original")

    if automatic:
        await maintenance_tasks._generate_round_compress(
            state=state, session_id=session.id, rounds=5, tail_index=1, history_text="original",
        )
    else:
        summary = await slash_handler._handle_compress(state=state)

        if result == "summary":
            assert summary == "summary"
        else:
            assert summary is None

    assert generate.await_count == 3
    assert session.messages == ["original"]
    assert session.active_messages == ["original"]
    assert session.latest_compression is None

    if automatic:
        assert outputs == []

    for attempt in range(1, 4):
        assert any(f"({attempt}/3)" in text for text in outputs + labels)

    if result == "summary":
        if automatic:
            assert state._round_compress_pending["compressed"] == "summary"
            save.assert_not_awaited()
        else:
            save.assert_awaited_once_with(
                agent_run=state.agent_run, session=session, compressed_text="summary", model="model",
            )
    else:
        save.assert_not_awaited()
        assert state.pending_context == "original context"
        assert state._round_compress_pending is None
        assert state._round_compress_rounds == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_compression_cancellation_does_not_retry(monkeypatch, automatic):
    """Propagate cancellation without retrying or committing history"""
    generate = AsyncMock(side_effect=asyncio.CancelledError())
    state = SimpleNamespace(
        session=SimpleNamespace(id="session", message_count=1, latest_compression=None),
        agent_run=object(), frontend_maintenance=SimpleNamespace(generate_compression=generate),
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        _round_compress_task=None,
    )
    monkeypatch.setattr(maintenance_tasks, "_static", lambda **kwargs: None)
    monkeypatch.setattr(maintenance_tasks, "tr", lambda **kwargs: kwargs["key"])
    monkeypatch.setattr(slash_handler, "_tr", lambda state, key: key)
    monkeypatch.setattr(slash_handler, "_busy", lambda **kwargs: nullcontext())
    monkeypatch.setattr(maintenance_tasks, "_busy", lambda **kwargs: nullcontext())
    monkeypatch.setattr(slash_handler.CompressionService, "build_compress_text", lambda self: "original")

    with pytest.raises(expected_exception=asyncio.CancelledError):
        if automatic:
            await maintenance_tasks._generate_round_compress(
                state=state, session_id="session", rounds=1, tail_index=1, history_text="original",
            )
        else:
            await slash_handler._handle_compress(state=state)

    generate.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "stale", "save_failure", "generation_failure", "cancelled"])
async def test_automatic_compression_indicator_and_summary(monkeypatch, outcome):
    """Render automatic compression progress and print only successfully applied summaries"""
    dynamic = {}
    shell = Mock()
    shell.set_dynamic.side_effect = lambda *, key, renderable: dynamic.update({key: renderable})
    shell.clear_dynamic.side_effect = lambda *, key: dynamic.pop(key)
    marker = Mock(return_value=123.0)
    session = SimpleNamespace(id="session", compression_round_count=5, context_tokens=20)

    async def generate(*, history_text):
        """Check the live spinner while the model request is running"""
        assert history_text == "original"
        assert dynamic["busy"]().text.plain.startswith("sh.compressing (")
        marker.assert_not_called()

        if outcome == "generation_failure":
            raise RuntimeError("unavailable")

        if outcome == "cancelled":
            raise asyncio.CancelledError()

        return " summary ", "model"

    commit = AsyncMock()

    if outcome == "save_failure":
        commit.side_effect = RuntimeError("cannot save")

    state = SimpleNamespace(
        shell=shell, session=session, agent_run=object(), pending_context="original context",
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=Mock())),
        frontend_maintenance=SimpleNamespace(
            generate_compression=generate, commit_compression=commit,
            source_is_current=Mock(return_value=outcome != "stale"),
        ),
        agent_queue=SimpleNamespace(busy=True), mascot_hooks=None,
        _round_compress_task=None, _round_compress_pending=None, _round_compress_rounds=5,
    )
    monkeypatch.setattr(activity_display, "current_ui_settings", lambda: SimpleNamespace(get=lambda *, key: {"styles.strong": "bold", "spinner.rich_name": "dots"}[key]))
    monkeypatch.setattr(activity_display, "t", lambda *, role: "blue")
    monkeypatch.setattr(maintenance_tasks, "tr", lambda *, key: key)
    monkeypatch.setattr(maintenance_tasks, "print_compressed_marker", marker)

    if outcome == "cancelled":
        with pytest.raises(expected_exception=asyncio.CancelledError):
            await maintenance_tasks._generate_round_compress(
                state=state, session_id="session", rounds=5, tail_index=1, history_text="original",
            )
    else:
        await maintenance_tasks._generate_round_compress(
            state=state, session_id="session", rounds=5, tail_index=1, history_text="original",
        )

    assert dynamic == {}
    marker.assert_not_called()
    applied = await maintenance_tasks._apply_pending_round_compress(state=state)
    assert applied is (outcome == "success")

    if outcome == "success":
        commit.assert_awaited_once_with(
            agent_run=state.agent_run, session=session, compressed_text="summary", tail_index=1, model="model",
        )
        marker.assert_called_once_with(summary="summary")
        assert state.compressed_at == 123.0
        assert state.pending_context is None
    else:
        marker.assert_not_called()
        assert state.pending_context == "original context"

        if outcome != "save_failure":
            commit.assert_not_awaited()
