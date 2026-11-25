import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from necli.application.diagnostics import NullDiagnosticSink
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.model_invocation import ApplicationModelGateway, ModelInvocationService
from necli.application.sessions.session import Session
from necli.bootstrap.providers import create_provider_services
from necli.core.models.agent import ModelSelection
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.chatgpt import transport
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.runtime.result_cache import ResultCache


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("target_account", ["account-a", "account-b"])
async def test_router_account_switch_preserves_session_affinity_until_invalidation(tmp_path, monkeypatch, stream, target_account):
    """Exercise model activation and OAuth HTTP requests without resetting transport affinity"""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    configuration._save_apis(data={"providers": [
        {"id": account, "name": account, "type": "chatgpt", "base_url": "https://example.invalid", "models": [{"id": "sol", "context_window": 4096}]}
        for account in ("account-a", "account-b")
    ] + [{"id": "judge", "name": "Judge", "type": "openai_compatible", "requires_auth": False, "base_url": "https://example.invalid", "models": [{"id": "judge", "context_window": 4096}]}]})
    configuration.save_router(router_id="auto", name="Auto", routes=[{"provider_id": "account-a", "model_id": "sol"}])
    configuration.set_router_settings(router_id="auto", mode="automatic")
    values = {"helper_provider": "judge", "helper_model": "judge", "reasoning_effort": "high"}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    services = create_provider_services(configuration=configuration, settings=settings, definitions_directory=tmp_path / "definitions")
    requests = []

    async def handle(request):
        """Record real wire requests and serve deterministic completion events"""
        body = json.loads(s=request.content)

        if body["model"] == "judge":
            return httpx.Response(status_code=200, json={"choices": [{"message": {"role": "assistant", "content": "1"}, "finish_reason": "stop"}]})

        requests.append((dict(request.headers), body))
        events = [
            {"type": "response.output_text.delta", "delta": "answer"},
            {"type": "response.completed", "response": {"model": "sol", "usage": {"input_tokens": 2048, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 1024}}}},
        ]
        return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, text="".join(f"data: {json.dumps(obj=event)}\n\n" for event in events))

    original = BaseProvider._http_client_kwargs

    def client_kwargs(self, dynamic_timeout):
        """Attach an in-process HTTP server to the actual provider pipeline"""
        options = original(self, dynamic_timeout=dynamic_timeout)
        options["transport"] = httpx.MockTransport(handler=handle)
        return options

    async def access(*, provider_id, force_refresh=False):
        """Supply isolated account credentials without external authentication"""
        assert not force_refresh
        return f"token-{provider_id}", provider_id

    def refresh_usage(*, provider_id, proxy):
        """Keep subscription polling outside the transport regression"""
        assert provider_id in ("account-a", "account-b")
        assert proxy == ""

    monkeypatch.setattr(BaseProvider, "_http_client_kwargs", client_kwargs)
    monkeypatch.setattr(transport, "get_chatgpt_access", access)
    monkeypatch.setattr(transport, "schedule_chatgpt_usage_refresh", refresh_usage)
    gateway = ProviderModelGateway(provider_factory=services.registry.get_provider, settings=settings)

    def invoker(*, session):
        """Build the real application request preparation service"""
        return ModelInvocationService(session=session, diagnostics=NullDiagnosticSink(), cache=ResultCache(), read_images=Mock(return_value=[]), sanitize=lambda *, text: text, prune_options=lambda *, capabilities: {})

    application = ApplicationModelGateway(gateway=gateway, invoker_factory=invoker, schema_provider=lambda *, descriptors: [])
    session = Session(pricing=Mock(), token_counter=LocalTokenCounter())
    run = SimpleNamespace(conversation=application.open(selection=ModelSelection(provider_id="routers", model_id="auto")), session=session, runtime=SimpleNamespace(model_gateway=application))

    def replace(*, conversation):
        """Replace the run conversation and its selected model together"""
        run.conversation = conversation
        run.model = conversation.selection

    run.replace_conversation = replace
    invalidation = Mock(side_effect=services.registry.invalidate_provider_instances)
    changed = Mock()
    runtime = FrontendRuntimeService(agent_run=run, invalidate_model_callback=invalidation, on_model_changed=changed)
    request = ModelRequest(messages=(ModelMessage(role="user", content="first"),), system_prompt="Stable instructions", stream=stream)
    result = await run.conversation.invoke(request=request)
    assert isinstance(result, Completed)
    assert result.message.content == "answer"
    first_provider = services.registry.get_provider(provider_id="account-a", model_id="sol", reasoning_effort="high")
    session.add_user_message(content="first")
    session.add_assistant_message(content="answer", model="sol")
    await runtime.activate_model(provider_id=target_account, model_id="sol", display_name="Sol")
    result = await run.conversation.invoke(request=ModelRequest(messages=(ModelMessage(role="user", content="second"),), system_prompt="Stable instructions", stream=stream))
    assert isinstance(result, Completed)
    assert result.message.content == "answer"
    invalidation.assert_not_called()
    changed.assert_called_once()
    assert len(requests) == 2
    first_headers, first_body = requests[0]
    second_headers, second_body = requests[1]
    assert first_headers["chatgpt-account-id"] == "account-a"
    assert second_headers["chatgpt-account-id"] == target_account
    assert first_body["model"] == second_body["model"] == "sol"
    assert first_body["reasoning"] == second_body["reasoning"] == {"effort": "high", "summary": "auto"}
    assert first_body["input"] == second_body["input"][:len(first_body["input"])]

    if target_account == "account-a":
        assert first_headers["session-id"] == second_headers["session-id"]
    else:
        assert first_headers["session-id"] != second_headers["session-id"]
        assert first_headers["authorization"] != second_headers["authorization"]

    await runtime.activate_model(provider_id="routers", model_id="auto")
    result = await run.conversation.invoke(request=request)
    assert isinstance(result, Completed)
    assert requests[2][0]["session-id"] == first_headers["session-id"]
    assert services.registry.get_provider(provider_id="account-a", model_id="sol", reasoning_effort="high") is first_provider
    runtime.invalidate_model()
    invalidation.assert_called_once_with()
    renewed = services.registry.get_provider(provider_id="account-a", model_id="sol", reasoning_effort="high")
    assert renewed is not first_provider
    assert renewed._session_id != first_headers["session-id"]
