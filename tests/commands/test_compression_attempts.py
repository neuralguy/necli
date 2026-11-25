import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.interfaces.cli.commands import activity_display, maintenance_tasks, slash_handler
from necli.interfaces.cli.commands.helpers import InterruptController
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_INTERRUPT


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["summary", "", RuntimeError("unavailable")])
@pytest.mark.parametrize("automatic", [False, True])
async def test_compression_attempts_preserve_history_until_success(monkeypatch, result, automatic):
    """Retry compression while preserving history and only save a successful summary"""
    if isinstance(result, Exception):
        generate = AsyncMock(side_effect=[RuntimeError("first"), RuntimeError("second"), result])
    else:
        generate = AsyncMock(side_effect=[RuntimeError("first"), RuntimeError("second"), (result, "model")])
    save = AsyncMock()
    session = SimpleNamespace(
        id="session", message_count=5, latest_compression=None,
        active_messages=["original"], messages=["original"], compression_round_count=0,
    )

    async def persist(**kwargs):
        """Record the summary produced by a successful compression"""
        session.latest_compression = SimpleNamespace(summary=kwargs["compressed_text"])

    save.side_effect = persist
    state = SimpleNamespace(
        session=session, agent_run=object(), pending_context="original context", msg_num=5,
        interrupt_controller=InterruptController(), shell=None,
        frontend_maintenance=SimpleNamespace(generate_compression=generate),
        frontend_sessions=SimpleNamespace(compress=save),
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        agent_queue=SimpleNamespace(busy=True), _round_compress_rounds=5,
        _round_compress_pending=None, _round_compress_task=None,
    )
    monkeypatch.setattr(maintenance_tasks, "_static", lambda **kwargs: None)
    monkeypatch.setattr(maintenance_tasks, "tr", lambda **kwargs: kwargs["key"])
    monkeypatch.setattr(slash_handler, "_tr", lambda state, key: key)
    monkeypatch.setattr(slash_handler, "_print", lambda state, renderable: None)
    monkeypatch.setattr(slash_handler, "t", lambda *, role: "red")
    monkeypatch.setattr(slash_handler, "_busy", lambda **kwargs: nullcontext())
    monkeypatch.setattr(maintenance_tasks, "_busy", lambda **kwargs: nullcontext())
    monkeypatch.setattr(slash_handler, "print_compressed_marker", AsyncMock(return_value=1.0))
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

    if result == "summary" and not automatic:
        assert session.latest_compression.summary == "summary"
    else:
        assert session.latest_compression is None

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
        interrupt_controller=InterruptController(), shell=None,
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
@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("confirm", [False, True])
async def test_terminal_interrupt_confirms_compression_cancellation(monkeypatch, bound_ui_settings, automatic, confirm):
    """Route terminal interrupts to compression without stopping the main task"""
    started = asyncio.Event()
    release = asyncio.Event()
    notices = []
    controller = InterruptController()
    shell = Mock()
    shell.submissions = asyncio.Queue()
    shell.print_static.side_effect = lambda *, renderable: notices.append(renderable)
    context = SimpleNamespace(interrupted=False, hard_interrupted=False, interrupt_level=0)
    main_task = asyncio.create_task(coro=release.wait())
    controller.begin(task=main_task, context=context)

    async def generate(*, history_text, action="autoprune"):
        """Keep the model request open until cancellation or explicit release"""
        assert history_text == "original"

        if automatic:
            assert action == "autoprune"
        else:
            assert action == "compress"

        started.set()
        await release.wait()
        return "summary", "model"

    save = AsyncMock()
    session = SimpleNamespace(
        id="session", message_count=1, latest_compression=None, messages=["original"],
        compression_round_count=0,
    )

    async def persist(**kwargs):
        """Expose the successfully committed summary"""
        session.latest_compression = SimpleNamespace(summary=kwargs["compressed_text"])

    save.side_effect = persist
    state = SimpleNamespace(
        session=session, agent_run=object(), shell=shell, interrupt_controller=controller,
        frontend_maintenance=SimpleNamespace(generate_compression=AsyncMock(side_effect=generate)),
        frontend_sessions=SimpleNamespace(compress=save),
        frontend_services=SimpleNamespace(settings=bound_ui_settings, diagnostics=SimpleNamespace(record=Mock())),
        pending_context="original context", _round_compress_task=None,
        _round_compress_pending=None, agent_queue=SimpleNamespace(busy=True),
    )
    monkeypatch.setattr(target=slash_handler, name="_busy", value=lambda **kwargs: nullcontext())
    monkeypatch.setattr(target=maintenance_tasks, name="_busy", value=lambda **kwargs: nullcontext())
    monkeypatch.setattr(target=slash_handler.CompressionService, name="build_compress_text", value=lambda self: "original")
    monkeypatch.setattr(target=slash_handler, name="print_compressed_marker", value=AsyncMock(return_value=1.0))
    adapter = InteractiveAdapter(
        shell=shell, queue=Mock(), background_command="resume", run_immediate=AsyncMock(),
        interrupt=controller.escalate, mirror_user=Mock(), mark_working=Mock(),
        on_task_done=Mock(), refresh_appearance=Mock(),
    )

    if automatic:
        operation = maintenance_tasks._generate_round_compress(
            state=state, session_id="session", rounds=1, tail_index=1, history_text="original",
        )
    else:
        operation = slash_handler._handle_compress(state=state)

    task = asyncio.create_task(coro=operation)
    await asyncio.wait_for(fut=started.wait(), timeout=1)
    shell.submissions.put_nowait(item=(SUBMIT_INTERRUPT, None))
    shell.submissions.put_nowait(item=(SUBMIT_EOF, None))
    await adapter.run()
    assert len(notices) == 1
    assert not task.done()
    assert not controller.compression_task.done()
    assert context.interrupted is False

    if confirm:
        shell.submissions.put_nowait(item=(SUBMIT_INTERRUPT, None))
        shell.submissions.put_nowait(item=(SUBMIT_INTERRUPT, None))
        shell.submissions.put_nowait(item=(SUBMIT_EOF, None))
        await adapter.run()
    else:
        release.set()

    await asyncio.wait_for(fut=task, timeout=1)
    state.frontend_maintenance.generate_compression.assert_awaited_once()
    assert context.interrupt_level == 0
    assert context.hard_interrupted is False
    assert not main_task.cancelled()
    assert controller.compression_task is None
    assert session.messages == ["original"]

    if confirm:
        assert len(notices) == 2
        save.assert_not_awaited()
        assert session.latest_compression is None
        assert state._round_compress_pending is None
        assert state.pending_context == "original context"
    elif automatic:
        assert state._round_compress_pending["compressed"] == "summary"
    else:
        assert session.latest_compression.summary == "summary"

    release.set()
    await main_task
    controller.end(task=main_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "stale", "save_failure", "generation_failure", "cancelled"])
async def test_automatic_compression_applies_only_current_successful_summary(monkeypatch, outcome):
    dynamic = {}
    shell = Mock()
    shell.set_dynamic.side_effect = lambda *, key, renderable: dynamic.update({key: renderable})
    shell.clear_dynamic.side_effect = lambda *, key: dynamic.pop(key)
    marker = AsyncMock(return_value=123.0)
    session = SimpleNamespace(
        id="session", compression_round_count=5, context_tokens=20,
        latest_compression=SimpleNamespace(summary="summary with current plan"),
    )

    async def generate(*, history_text):
        """Check the source history and return or raise the selected outcome"""
        assert history_text == "original"
        assert "busy" in dynamic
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
        interrupt_controller=InterruptController(),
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
        marker.assert_awaited_once_with(summary="summary with current plan")
        assert state.compressed_at == 123.0
        assert state.pending_context is None
    else:
        marker.assert_not_called()
        assert state.pending_context == "original context"

        if outcome != "save_failure":
            commit.assert_not_awaited()
