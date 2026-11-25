import asyncio
from types import SimpleNamespace

import pytest

import necli.application.agent.subagent_api as subagent_api
from necli.application.model_access import ApplicationModelAccess
from necli.core.models.provider_messages import AIMessage, AIMessageChunk, ToolMessage
from necli.core.models.providers import ModelCapabilities
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from tests.agent.subagents.helpers import collaborators, control, runner


class RecordingSink:
    """Collect progress events from real auxiliary loops"""

    def __init__(self) -> None:
        """Initialize the collected events"""
        self.events = []

    def emit(self, *, event) -> None:
        """Record one emitted event"""
        self.events.append(event)


class ScriptedProvider:
    """Supply native invoke and stream responses to the adapter"""

    model_capabilities = ModelCapabilities()
    selected_model = "main"

    def __init__(self, *, streaming: bool, responses: list) -> None:
        """Store execution mode and scripted responses"""
        self.streaming = streaming
        self.responses = responses
        self.histories = []
        self.kwargs = []

    def refresh_credentials(self) -> None:
        """Match the provider lifecycle required by ProviderModelConversation"""
        return None

    def _reset_api_credential_index(self) -> None:
        """Match the per-request credential selection contract"""
        return None

    async def ainvoke(self, *, messages, **kwargs):
        """Record history and return the next native response"""
        self.histories.append(list(messages))
        self.kwargs.append(kwargs)
        response = self.responses.pop(0)

        if isinstance(response, BaseException):
            raise response

        return response

    async def astream(self, *, messages, **kwargs):
        """Record history and yield the next native response sequence"""
        self.histories.append(list(messages))
        self.kwargs.append(kwargs)
        response = self.responses.pop(0)

        if isinstance(response, BaseException):
            raise response

        for chunk in response:
            yield chunk

    def spend_usage(self, *, usage) -> None:
        """Reject auxiliary billing not present in the original loops"""
        raise AssertionError("Auxiliary loops must not add billing")

    @property
    def cache_cost_factors(self):
        """Match provider metadata consulted for normalized responses"""
        return (1.0, 1.0)


def model_access(*, provider):
    """Build real auxiliary access through an explicitly supplied provider factory"""
    return ApplicationModelAccess(
        schema_provider=lambda *, mode: [],
        gateway=ProviderModelGateway(
            provider_factory=lambda **kwargs: provider,
            settings=SimpleNamespace(get=lambda *, key, default=None: default),
        ),
    )


@pytest.mark.parametrize("streaming", [True, False])
def test_subagent_native_rounds(tmp_path, streaming):
    """Run streamed and non-streamed native tool rounds through the actual adapter"""
    native = {"id": "native-source-id", "name": "shell", "args": {"command": "pwd"}}
    usage = {"input_tokens": 7, "output_tokens": 3}
    final = "IMPLEMENTATION\nChecked working directory.\nCHANGED\nnone\nVERIFICATION\npwd - passed"

    if streaming:
        responses = [
            [
                AIMessageChunk(content="checking "),
                AIMessageChunk(content="workspace", tool_calls=[native], usage_metadata=usage),
            ],
            [
                AIMessageChunk(content=final[:25]),
                AIMessageChunk(content=final[25:], response_metadata={"terminal": True}),
            ],
        ]
    else:
        responses = [
            AIMessage(
                content=[{"text": "checking workspace"}], tool_calls=[native], usage_metadata=usage
            ),
            AIMessage(content=final),
        ]

    provider = ScriptedProvider(streaming=streaming, responses=responses)
    sink = RecordingSink()
    # A scout is deliberately unable to run a process tool.  Use a role
    # allowed to run shell when testing native tool-call round trips.
    worker = runner(
        index=0,
        prompt="inspect",
        provider_id="p",
        model_id="main",
        proof="x",
        event_sink=sink,
        run_id="r",
        control=control(),
        lease=None,
        role="implement",
        project_root=str(tmp_path),
        model_access=model_access(provider=provider),
    )
    result = asyncio.run(worker.run())
    assert result == (final, 2, None)
    tool_result = next(
        message for message in provider.histories[1] if isinstance(message, ToolMessage)
    )
    assert tool_result.tool_call_id == "native-source-id"
    assert str(tmp_path) in tool_result.content
    assert provider.kwargs[0]["tool_choice"] == "auto"
    schemas = provider.kwargs[0]["tools"]
    assert "write_file" not in {schema["function"]["name"] for schema in schemas}
    shell = next(schema for schema in schemas if schema["function"]["name"] == "shell")
    assert "background" not in shell["function"]["parameters"]["properties"]
    chunks = [event.text for event in sink.events if event.kind == "chunk"]

    if streaming:
        assert chunks == ["checking ", "checking workspace", final[:25], final]
    else:
        assert chunks == ["checking workspace", final]

    assert next(event.usage for event in sink.events if event.kind == "usage") == usage


def test_auxiliary_cancellation(tmp_path):
    """Check provider cancellation propagates through the subagent loop"""
    provider = ScriptedProvider(streaming=True, responses=[asyncio.CancelledError()])
    worker = runner(
        index=0,
        prompt="inspect",
        provider_id="p",
        model_id="main",
        proof="x",
        event_sink=RecordingSink(),
        run_id="r",
        control=control(),
        lease=None,
        role="scout",
        project_root=str(tmp_path),
        model_access=model_access(provider=provider),
    )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main=worker.run())


def test_model_resolution_uses_neutral_views():
    """Check local and global model resolution through provider views"""
    service = SimpleNamespace(
        get_provider=lambda *, provider_id: SimpleNamespace(
            enabled=True, models=[SimpleNamespace(model_id="main-id", display_name="Main Name")]
        ),
        resolve_model=lambda *, query: ("other", "global-id"),
    )
    routes = collaborators()["routes"]
    assert subagent_api.resolve_subagent_model(
        requested="Main Name",
        requested_provider=None,
        default_provider_id="p",
        default_model_id="main-id",
        routes=routes,
        providers=service,
    ) == ("p", "main-id")
    assert subagent_api.resolve_subagent_model(
        requested="global",
        requested_provider=None,
        default_provider_id="p",
        default_model_id="main-id",
        routes=routes,
        providers=service,
    ) == ("other", "global-id")
    assert subagent_api.resolve_subagent_task_model(
        requested_model=None,
        requested_provider=None,
        preset_model=None,
        role="implement",
        model_route="main",
        default_provider_id="p",
        default_model_id="main-id",
        routes=routes,
        providers=service,
    ) == ("p", "main-id")

