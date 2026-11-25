from __future__ import annotations

from types import SimpleNamespace

from necli.application.agent import headless_services
from necli.application.agent.headless_services import HeadlessTurnState
from necli.application.agent.interactive_services import InteractiveServices
from necli.application.agent.messages import is_likely_truncated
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


def test_headless_does_not_retry_proxy_error_text(monkeypatch):
    """Avoid conversation continuations for proxy failures"""
    monkeypatch.setattr(headless_services, "fire_stop_hooks", lambda **kwargs: (False, ""))
    events = []
    ctx = SimpleNamespace(
        event_handler=SimpleNamespace(
            emit=lambda *args, **kwargs: events.append(
                kwargs.get("event", args[0] if args else None)
            )
        )
    )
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
    continues = [
        policy.should_continue(response=AIMessage(content=ERROR_TEXT), calls=[]) for _ in range(4)
    ]
    assert continues == [False, False, False, False]
    assert policy.finished == ERROR_TEXT
    assert not any(getattr(event, "detail", None) == "api_error" for event in events)


TRUNCATED_TEXT = "x" * 45_000 + ","


def test_interactive_long_truncated_responses_have_retry_limit():
    assert is_likely_truncated(text=TRUNCATED_TEXT)
    events = []
    manager = SimpleNamespace(running=lambda: False, drain=lambda: [])
    ctx = SimpleNamespace(
        interrupted=False,
        background_manager=manager,
        has_running_subagents=lambda: False,
        event_handler=SimpleNamespace(
            emit=lambda *args, **kwargs: events.append(
                kwargs.get("event", args[0] if args else None)
            )
        ),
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
    assert continues == [True, True, True, False]
    assert policy.finished == TRUNCATED_TEXT
