import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.model_invocation import ModelInvocationService
from necli.application.prompts.runtime_events import format_runtime_event
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory
from necli.bootstrap.session import create_session_service
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, ToolMessage
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.compress_history import TOOL
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.interfaces.cli.commands import slash_handler


class Gateway:
    """Capture the actual provider request after history maintenance"""

    capabilities = None

    def open(self, *, selection):
        """Return the request-capturing conversation"""
        return self

    async def events(self, *, request):
        """Complete the next provider request with a deterministic response"""
        self.request = request
        yield Completed(message=None, metadata={"text": "continued", "raw_text": "continued", "usage": {}})


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["none", "generation", "persistence", "empty", "cancelled"])
async def test_compression_preserves_pending_batch_and_rolls_back_failures(tmp_path, monkeypatch, failure):
    """Exercise registry execution, manual UI workflow, persistence and provider continuation"""
    storage = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    session = storage.create(working_dir=str(object=tmp_path))
    session.add_user_message(content="large task")
    session.add_assistant_message(content="first major stage completed", model="model")
    gateway = Gateway()
    api = ApiSession(provider_id="test", model_id="model", gateway=gateway)
    api.add_user(content="large task")
    calls = [{"id": "compress-1", "name": "compress_history", "args": {}}, {"id": "read-1", "name": "read", "args": {"path": "file"}}]
    api.add_assistant(content="next stage", tool_calls=calls)
    pending = api.messages[-1]
    conversation = SimpleNamespace(session=api, reset=api.messages.clear)
    run = SimpleNamespace(conversation=conversation, context=SimpleNamespace(plan=None, plan_service=None))
    frontend = FrontendSessionService(session_service=storage)
    generate = AsyncMock(return_value=("summary of the first stage", "model"))

    if failure == "generation":
        generate.side_effect = RuntimeError("model unavailable")
    elif failure == "empty":
        generate.return_value = ("  ", "model")
    elif failure == "cancelled":
        generate.side_effect = asyncio.CancelledError()
    elif failure == "persistence":
        save = storage.save
        attempts = 0

        def fail_first_save(*, session):
            """Fail the initial commit while allowing the rollback to persist"""
            nonlocal attempts
            attempts += 1

            if attempts == 1:
                raise OSError("disk unavailable")

            save(session=session)

        monkeypatch.setattr(target=storage, name="save", value=fail_first_save)

    busy = Mock(return_value=nullcontext())
    monkeypatch.setattr(target=slash_handler, name="_busy", value=busy)
    monkeypatch.setattr(target=slash_handler, name="_print", value=Mock())
    monkeypatch.setattr(target=slash_handler, name="_tr", value=lambda state, key: key)
    monkeypatch.setattr(target=slash_handler, name="t", value=lambda *, role: "red")
    monkeypatch.setattr(target=slash_handler, name="print_compressed_marker", value=Mock(return_value=12.0))
    async def run_compression(*, coroutine, shell):
        """Run the requested maintenance coroutine without interactive cancellation"""
        return await coroutine

    state = SimpleNamespace(session=session, agent_run=run, pending_context=None, frontend_maintenance=SimpleNamespace(generate_compression=generate), frontend_sessions=frontend, frontend_services=SimpleNamespace(diagnostics=NullDiagnosticSink()), shell=None, interrupt_controller=SimpleNamespace(run_compression=run_compression))

    async def compress():
        """Use the same callback installed by terminal composition"""
        return await slash_handler._handle_compress(state=state, preserve_pending=True)

    registry = ToolRegistry()
    registry.register(tool=TOOL)
    context = SimpleNamespace(mode="agent", history_compressor=compress, event_handler=Mock(), permission_policy=None, result_cache=ResultCache())
    factory = RegistryRunToolServicesFactory(registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default), hooks=SimpleNamespace(run=lambda **kwargs: {}), diagnostics=NullDiagnosticSink(), cancellation_factory=Mock)
    services = factory(context=context, model=None, interaction=None, background=False)
    call = ToolCall(command="compress_history", tool_name="compress_history", id="compress-1")

    if failure == "cancelled":
        with pytest.raises(expected_exception=asyncio.CancelledError):
            await services.executor.execute(call=call, working_directory=tmp_path)

        assert api.messages[-1] is pending
        assert session.latest_compression is None
        assert generate.await_count == 1
        return

    result = await services.executor.execute(call=call, working_directory=tmp_path)
    assert api.messages[-1] is pending

    if failure != "none":
        assert result.status == "error"

        if failure == "persistence":
            assert generate.await_count == 1
        else:
            assert generate.await_count == 3

        assert session.latest_compression is None
        assert api.messages[0].content == "large task"
    else:
        assert result.status == "ok"
        assert session.latest_compression.summary == "summary of the first stage"
        assert api.messages[0].content == format_runtime_event("compressed_context", "summary of the first stage")
        assert len(session.messages) == 2
        assert storage.load(session_id=session.id).latest_compression.summary == "summary of the first stage"

    invoker = ModelInvocationService(session=api, diagnostics=NullDiagnosticSink(), cache=ResultCache(), read_images=lambda **kwargs: [], sanitize=lambda **kwargs: kwargs["text"], prune_options=lambda **kwargs: {})
    await invoker.send(text="", tool_results=[{"name": "compress_history", "output": result.output, "status": result.status}, {"name": "read", "output": "file contents", "status": "ok"}])
    native = gateway.request.native_messages
    assert sum(isinstance(message, AIMessage) and bool(message.tool_calls) for message in native) == 1
    assert [message.tool_call_id for message in native if isinstance(message, ToolMessage)] == ["compress-1", "read-1"]
    assert api.messages[-1].content == "continued"

    if failure == "none":
        session.add_assistant_message(content="second major stage completed", model="model")
        api.add_assistant(content="compress again", tool_calls=[{"id": "compress-2", "name": "compress_history", "args": {}}])
        second = await services.executor.execute(call=ToolCall(command="compress_history", tool_name="compress_history", id="compress-2"), working_directory=tmp_path)
        assert second.status == "ok"
        assert len(session.compressions) == 2
        assert api.messages[-1].tool_calls[0]["id"] == "compress-2"

    assert TOOL.descriptor.policy.stream_phase == "after_stream"
    assert AgentMode.PLANNING not in TOOL.descriptor.policy.allowed_modes


@pytest.mark.asyncio
async def test_compression_is_not_offered_without_workflow():
    """Keep the tool unavailable to runs without a session compression workflow"""
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    factory = RegistryRunToolServicesFactory(registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default), hooks=None, diagnostics=None, cancellation_factory=Mock)
    context = SimpleNamespace(mode="agent", event_handler=None, permission_policy=None)
    services = factory(context=context, model=None, interaction=None, background=False)
    assert services.catalog.get(name="compress_history") is None
