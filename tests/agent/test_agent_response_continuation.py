from __future__ import annotations

from types import SimpleNamespace

import pytest

from necli.application.agent import headless_services
from necli.application.agent.headless_services import HeadlessTurnState
from necli.application.agent.interactive_services import InteractiveServices
from necli.application.agent.messages import is_likely_truncated
from necli.application.prompts.context import FINISH_REQUIRED_CONTINUATION, INCOMPLETE_RESPONSE_CONTINUATION
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import AIMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from tests.agent.test_interactive_iteration import run_turn

ERROR_TEXT = "ask_proxy HTTP error 503: upstream unavailable"


def test_interactive_does_not_retry_proxy_error_text(tmp_path, monkeypatch):
    """Leave proxy failures to the provider retry owner"""
    scripts = [
        [Completed(message=ModelMessage(role="assistant", content=ERROR_TEXT))] for _ in range(4)
    ]
    text, conversation, recorder, rounds, _ = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=scripts,
    )
    assert text == ERROR_TEXT
    assert len(conversation.requests) == 1
    assert rounds[0].iterations == 1
    assert sum(msg[0] == "assistant" for msg in recorder.records) == 1


def test_headless_requires_finish_for_text_only_response(monkeypatch):
    """Reject text-only completion after bounded explicit finish reminders"""
    monkeypatch.setattr(headless_services, "fire_stop_hooks", lambda **kwargs: (False, ""))
    ctx = SimpleNamespace(event_handler=SimpleNamespace(emit=lambda *args, **kwargs: None))
    model = SimpleNamespace(
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="test"),), system_prompt=""
        )
    )
    policy = HeadlessTurnState(
        context=ctx,
        model=model,
        conversation=object(),
        execute_batch=None,
        hooks=object(),
        background=SimpleNamespace(drain=lambda: []),
    )
    for _ in range(3):
        assert policy.should_continue(response=AIMessage(content="Answer"), calls=[]) is True
        assert model.canonical_request.messages == (ModelMessage(role="user", content=FINISH_REQUIRED_CONTINUATION),)

    with pytest.raises(RuntimeError, match="Model did not call finish after three reminders"):
        policy.should_continue(response=AIMessage(content="Answer"), calls=[])

    assert policy.finished == ""


@pytest.mark.parametrize("finish_reason", ["length", "max_tokens", "max_output_tokens"])
def test_headless_token_limit_continues_three_times(monkeypatch, finish_reason):
    """Bound explicit token-limit continuations and preserve the final response"""
    monkeypatch.setattr(headless_services, "fire_stop_hooks", lambda **kwargs: (False, ""))
    model = SimpleNamespace(canonical_request=ModelRequest(messages=(), system_prompt=""))
    policy = HeadlessTurnState(
        context=SimpleNamespace(event_handler=SimpleNamespace(emit=lambda **kwargs: None)),
        model=model,
        conversation=object(),
        execute_batch=None,
        hooks=object(),
        background=object(),
    )
    response = AIMessage(content="Partial answer", response_metadata={"finish_reason": finish_reason})

    for _ in range(3):
        assert policy.should_continue(response=response, calls=[]) is True
        assert model.canonical_request.messages == (ModelMessage(role="user", content=INCOMPLETE_RESPONSE_CONTINUATION),)

    assert policy.should_continue(response=response, calls=[]) is True
    assert policy.auto_continue_count == 3
    assert model.canonical_request.messages == (ModelMessage(role="user", content=FINISH_REQUIRED_CONTINUATION),)


@pytest.mark.parametrize("finish_reason, stream_incomplete", [("stop", False), ("length", True)])
def test_headless_does_not_continue_normal_or_incomplete_stream_response(monkeypatch, finish_reason, stream_incomplete):
    """Keep normal completion and incomplete transport outside token-limit retries"""
    monkeypatch.setattr(headless_services, "fire_stop_hooks", lambda **kwargs: (False, ""))
    policy = HeadlessTurnState(
        context=SimpleNamespace(event_handler=SimpleNamespace(emit=lambda **kwargs: None)),
        model=SimpleNamespace(canonical_request=ModelRequest(messages=(), system_prompt="")),
        conversation=object(),
        execute_batch=None,
        hooks=object(),
        background=object(),
    )
    response = AIMessage(content="Answer", response_metadata={"finish_reason": finish_reason, "stream_incomplete": stream_incomplete})
    assert policy.should_continue(response=response, calls=[]) is True
    assert policy.auto_continue_count == 0
    assert policy.model.canonical_request.messages == (ModelMessage(role="user", content=FINISH_REQUIRED_CONTINUATION),)


TRUNCATED_TEXT = "x" * 45_000 + ","


def test_interactive_long_truncated_responses_have_retry_limit():
    assert is_likely_truncated(text=TRUNCATED_TEXT)
    manager = SimpleNamespace(running=lambda: False, drain=lambda: [])
    ctx = SimpleNamespace(
        interrupted=False,
        background_manager=manager,
        has_running_subagents=lambda: False,
        event_handler=SimpleNamespace(emit=lambda *args, **kwargs: None),
    )
    adapter = SimpleNamespace(
        ctx=ctx,
        session=None,
        model="mock",
        execution_state=SimpleNamespace(inline_calls=[], inline_results=[]),
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="test"),),
            system_prompt="",
        ),
    )
    services = InteractiveServices(
        adapter=adapter,
        clean=lambda *, text: text,
        dedupe=lambda *, calls: calls,
        collect_images=lambda **kwargs: [],
        partition_background=lambda **kwargs: ("", []),
        stop_hooks=lambda **kwargs: (False, ""),
        refresh_status=lambda **kwargs: None,
        execute_batch=None,
        stop_hook_limit=3,
        hooks=object(),
        background=manager,
    )
    response = AIMessage(content=TRUNCATED_TEXT)
    continues = [services.should_continue(response=response, calls=[]) for _ in range(4)]
    assert continues == [True, True, True, False]
    assert services.final_text == TRUNCATED_TEXT


def test_headless_long_truncated_responses_have_retry_limit(monkeypatch):
    monkeypatch.setattr(headless_services, "fire_stop_hooks", lambda **kwargs: (False, ""))
    ctx = SimpleNamespace(event_handler=SimpleNamespace(emit=lambda *, event: None))
    model = SimpleNamespace(
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="test"),),
            system_prompt="",
        )
    )
    policy = HeadlessTurnState(
        context=ctx,
        model=model,
        conversation=object(),
        execute_batch=None,
        hooks=object(),
        background=SimpleNamespace(drain=lambda: []),
    )
    continues = [
        policy.should_continue(response=AIMessage(content=TRUNCATED_TEXT), calls=[])
        for _ in range(4)
    ]
    assert continues == [True, True, True, True]
    assert policy.truncated_retries == 3
    assert policy.model.canonical_request.messages == (ModelMessage(role="user", content=FINISH_REQUIRED_CONTINUATION),)
