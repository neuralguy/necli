import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.agent.turn import AgentTurn, use_agent_turn
from necli.core.models.agent_events import RoundProgressEvent
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_access import ApplicationModelAccess
from necli.application.model_invocation import ApplicationModelConversation, ModelInvocationService
from necli.application.conversation import ApiSession
from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, AIMessageChunk
from necli.core.models.request import ModelRequest
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.providers.router_provider import RouterProvider
from necli.interfaces.cli.ui.agent import working_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from tests.agent.test_stream_request import make_context
from tests.apis.test_provider_gateway_transport_contract import Settings


class RoutedProvider(BaseProvider):
    """Produce deterministic routed output without network requests"""

    def __init__(self, *, model, fail):
        """Store a candidate identity and its failure behavior"""
        super().__init__(model=model)
        self.fail = fail

    async def ainvoke(self, *, messages, **kwargs):
        """Return a complete response or reject the route"""
        if self.fail:
            raise RuntimeError("Route unavailable")

        return AIMessage(content="answer")

    async def astream(self, *, messages, **kwargs):
        """Stream a response or reject the route before its first chunk"""
        if self.fail:
            raise RuntimeError("Route unavailable")

        yield AIMessageChunk(content="answer")


@pytest.mark.parametrize("streaming", [True, False])
@pytest.mark.parametrize("fallback", [True, False])
@pytest.mark.parametrize("application_conversation", [True, False])
def test_router_model_reaches_working(monkeypatch, bound_ui_settings, tmp_path, streaming, fallback, application_conversation):
    """Exercise routed transport through the stream adapter and working projection"""
    monkeypatch.setattr(working_view, "get_shell", lambda: None)
    projection = CliAgentProjection()
    context, events = make_context(tmp_path=tmp_path)
    projection.context = context

    def emit(*, event):
        """Capture events and apply them to the actual terminal projection"""
        events.append(event)
        previous_model = None

        if projection.working is not None and projection.working.active:
            previous_model = projection.working.model

        projection.emit(event=event)

        if isinstance(event, RoundProgressEvent) and event.kind == "continue" and previous_model is not None:
            assert projection.working.model == previous_model

    context.event_handler = SimpleNamespace(emit=emit)
    router = RouterProvider(
        router_id="router",
        routes=[{"provider_id": "p", "model_id": "first"}, {"provider_id": "p", "model_id": "second"}],
        route_resolver=lambda *, provider_id, model_id, **kwargs: RoutedProvider(model=model_id, fail=fallback and model_id == "first"),
        streaming=streaming,
    )
    decisions = []

    async def classify(*, messages):
        """Record automatic selection without a network classifier"""
        decisions.append(messages)
        return router.routes

    router.mode = "automatic"
    monkeypatch.setattr(router, "_automatic_routes", classify)
    gateway = ProviderModelGateway(provider_factory=lambda **kwargs: router, settings=Settings())
    conversation = gateway.open(selection=ModelSelection(provider_id="routers", model_id="router"))

    if application_conversation:
        session = ApiSession(provider_id="routers", model_id="router", gateway=gateway)
        invoker = ModelInvocationService(
            session=session, diagnostics=NullDiagnosticSink(), cache=None,
            read_images=lambda **kwargs: [], sanitize=lambda *, text: text,
            prune_options=lambda **kwargs: {},
        )
        conversation = ApplicationModelConversation(session=session, invoker=invoker, schema_provider=lambda **kwargs: [])

    adapter = StreamRequestAdapter(canonical_request=ModelRequest(messages=(), system_prompt=""), conversation=conversation, model="router", ctx=context)

    async def scenario():
        """Request two rounds and check the rendered model and request counters"""
        for iteration in (1, 2):
            response = await adapter.request(schemas=[], iteration=iteration)
            assert response.content == "answer"
            expected = "first"

            if fallback:
                expected = "second"

            assert projection.working.model == expected
            assert projection.working.ai_requests == iteration
            header = projection.working.render().renderables[0].plain
            assert f"({expected})" in header
            assert "router" not in header

    async def run_turns():
        """Reuse selection within each turn and reset it for the next user input"""
        for round_index in (1, 2):
            turn = AgentTurn(operation=scenario, is_interrupted=lambda: False)
            projection.emit(event=RoundProgressEvent(kind="start", model="router"))

            with use_agent_turn(turn=turn):
                result = await turn.run()

            assert result.text is None
            assert len(decisions) == round_index

    asyncio.run(run_turns())


@pytest.mark.parametrize("streaming", [True, False])
def test_auxiliary_model_does_not_replace_waiting_main_model(monkeypatch, bound_ui_settings, streaming):
    """Keep the routed main model visible during auxiliary provider requests"""
    monkeypatch.setattr(working_view, "get_shell", lambda: None)
    projection = CliAgentProjection()
    projection.emit(event=RoundProgressEvent(kind="start", model="router"))
    projection.emit(event=RoundProgressEvent(kind="model", model="main-route"))
    projection.emit(event=RoundProgressEvent(kind="waiting"))
    gateway = ProviderModelGateway(
        provider_factory=lambda **kwargs: RoutedProvider(model="worker-model", fail=False),
        settings=Settings(),
    )
    access = ApplicationModelAccess(schema_provider=lambda **kwargs: [], gateway=gateway)
    chunks = []
    on_chunk = None

    if streaming:
        on_chunk = chunks.append

    async def scenario():
        """Execute an auxiliary request against the real provider gateway"""
        response = await access.request(
            selection=ModelSelection(provider_id="p", model_id="worker-model"),
            messages=[], tools=[], on_chunk=on_chunk, event_sink=projection,
        )
        assert response.content == "answer"
        assert projection.working.model == "main-route"
        header = projection.working.render().renderables[0].plain
        assert "(main-route)" in header
        assert "worker-model" not in header

    asyncio.run(scenario())
