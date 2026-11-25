from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands import slash_handler


@pytest.mark.asyncio
async def test_poke_history_is_run_local():
    received = []

    class Shell:
        def __init__(self):
            self.mascot_talk = SimpleNamespace(pick=lambda **kwargs: "Thinking")
            self._mascot_question = "why"
            self._mascot_complete = False
            self.answers = []

        async def mascot_think(self, **_):
            await asyncio.Future()

        async def mascot_reveal(self, *, question, text):
            self.answers.append((question, text))

    async def poke_answer(**kwargs):
        received.append(kwargs)
        return "happy", "response"

    from necli.interfaces.cli.commands.slash_handler import PokeRetrySink

    first = SimpleNamespace(
        poke_answer=poke_answer,
        poke_history=[],
        frontend_services=SimpleNamespace(
            diagnostics=SimpleNamespace(record=lambda **kwargs: None)
        ),
    )
    second = SimpleNamespace(
        poke_answer=poke_answer,
        poke_history=[],
        frontend_services=SimpleNamespace(
            diagnostics=SimpleNamespace(record=lambda **kwargs: None)
        ),
    )
    shell = Shell()
    await slash_handler._run_poke(state=first, shell=shell, question="why", context_block="context")
    assert first.poke_history == [("why", "response")]
    assert second.poke_history == []
    assert shell.answers == [("why", "response")]
    assert received[0]["question"] == "why"
    assert received[0]["context_block"] == "context"
    assert isinstance(received[0]["event_sink"], PokeRetrySink)


@pytest.mark.asyncio
async def test_poke_retry_persists_during_animation_and_ignores_replaced_question():
    from necli.core.models.streaming import ModelRetryScheduled
    from necli.interfaces.cli.commands.slash_handler import PokeRetrySink
    from necli.interfaces.cli.ui.shell import Shell

    shell = SimpleNamespace(_mascot_question="why", _mascot_retry="", _mascot_answer="", invalidate=lambda: None)
    sink = PokeRetrySink(shell=shell, question="why", phrase="Thinking")
    task = asyncio.create_task(Shell.mascot_think(self=shell, question="why", phrase="Thinking"))
    await asyncio.sleep(0)
    sink.emit(event=ModelRetryScheduled(attempt=1, total=3, error=TimeoutError(), delay=1))
    retry = shell._mascot_retry
    assert "1/3" in retry
    assert "TimeoutError" in retry
    await asyncio.sleep(0.45)
    assert retry in shell._mascot_answer
    shell._mascot_question = "another"
    sink.emit(event=ModelRetryScheduled(attempt=2, total=3, error=ValueError(), delay=1))
    assert shell._mascot_retry == retry
    await task


@pytest.mark.asyncio
async def test_compress_uses_owned_services_and_does_not_discard_history_on_failure(monkeypatch):
    from contextlib import nullcontext

    outputs = []
    calls = []

    class FakeCompression:
        def __init__(self, *, session):
            self.session = session

        def build_compress_text(self):
            return "prior conversation"

    async def generate(*, history_text, action):
        calls.append(("generate", history_text, action))
        return "  condensed  ", "helper-model"

    async def save(*, agent_run, session, compressed_text, model):
        calls.append(("save", agent_run, session, compressed_text, model))
        raise OSError("disk full")

    for name, value in {
        "CompressionService": FakeCompression,
        "_busy": lambda **kw: nullcontext(),
        "_tr": lambda state, key: key,
        "_print": lambda state, renderable: outputs.append(renderable),
        "escape": lambda text: text,
        "t": lambda **kw: "red",
    }.items():
        monkeypatch.setattr(slash_handler, name, value)
    session = SimpleNamespace(
        id="session-01",
        message_count=3,
        latest_compression=None,
        active_messages=["a"],
        compression_round_count=0,
    )
    run = object()
    state = SimpleNamespace(
        session=session,
        agent_run=run,
        frontend_maintenance=SimpleNamespace(generate_compression=generate),
        interrupt_controller=SimpleNamespace(
            run_compression=lambda *, coroutine, shell: coroutine
        ),
        shell=None,
        frontend_sessions=SimpleNamespace(compress=save),
        frontend_services=SimpleNamespace(
            diagnostics=SimpleNamespace(record=lambda **kwargs: None)
        ),
        pending_context="keep-this",
        msg_num=3,
    )
    result = await slash_handler._handle_compress(state=state)
    assert result is None
    assert calls == [
        ("generate", "prior conversation", "compress"),
        ("save", run, session, "condensed", "helper-model"),
    ]
    assert state.pending_context == "keep-this"
    assert any("disk full" in str(message) for message in outputs)

