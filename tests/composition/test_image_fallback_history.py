import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.history_mapper import restore_api_session_history
from necli.application.model_helpers import ModelHelperService
from necli.application.model_invocation import ModelInvocationService
from necli.application.model_routes import ModelRoute
from necli.application.prompts.helpers import (
    IMAGE_DESCRIPTION_PROMPT,
    build_poke_prompt,
    build_recap_prompt,
)
from necli.bootstrap.session import create_session_service
from necli.infrastructure.filesystem.images import read_images
from necli.core.models.agent import ModelSelection
from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.provider_messages import AIMessage
from necli.core.models.streaming import ModelRetryScheduled
from necli.infrastructure.providers import _retry
from necli.infrastructure.providers.base import BaseProvider, _RetryableStreamError
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.interfaces.cli.commands import turn_execution


def photo_runtime(*, monkeypatch, tmp_path, stream, configured=True):
    """Connect application image handling to the real HTTP provider and disk sessions"""
    state = SimpleNamespace(reject_images=True, reject_status=503, image_stream_error=None, helper_status=None, text_failures=0, requests=[], events=[], stream=stream)
    image = tmp_path / "chart.png"
    image.write_bytes(data=b"original photo")
    newer_image = tmp_path / "diagram.png"
    newer_image.write_bytes(data=b"second photo")

    def respond(request):
        """Reject main-model images and return real JSON or SSE protocol responses"""
        payload = json.loads(s=request.content)
        state.requests.append(payload)
        model = payload["model"]
        has_images = any(
            isinstance(message["content"], list)
            and any(part.get("type") == "image_url" for part in message["content"])
            for message in payload["messages"]
        )

        if model == "main" and has_images and state.image_stream_error is not None:
            return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, text=state.image_stream_error)

        if model == "main" and state.reject_images and has_images:
            return httpx.Response(status_code=state.reject_status, json={"error": {"message": "images are not supported"}})

        if model == "main" and not has_images and state.text_failures:
            state.text_failures -= 1
            return httpx.Response(status_code=503, json={"error": {"message": "temporarily unavailable"}})

        text = "answer"

        if model == "helper":
            if state.helper_status is not None:
                return httpx.Response(status_code=state.helper_status, json={"error": {"message": "The requested model is not available"}})

            text = "a chart"

            if payload["messages"][0]["content"][-1]["image_url"]["url"].endswith("c2Vjb25kIHBob3Rv"):
                text = "a diagram"

        if payload.get("stream"):
            chunk = json.dumps(obj={"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]})
            return httpx.Response(
                status_code=200, headers={"content-type": "text/event-stream"},
                text=f"data: {chunk}\n\ndata: [DONE]\n\n",
            )

        return httpx.Response(status_code=200, json={"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]})

    def factory(*, provider_id, model_id, **options):
        """Construct a real provider with only its HTTP endpoint replaced"""
        provider = BaseProvider(model=model_id, streaming=stream)
        provider._api_url = "https://example.invalid/v1/chat/completions"
        monkeypatch.setattr(
            target=provider, name="_http_client_kwargs",
            value=lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=respond)},
        )
        return provider

    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    gateway = ProviderModelGateway(provider_factory=factory, settings=settings)
    active = ApiSession(provider_id="main", model_id="main", gateway=gateway)
    routes = SimpleNamespace(effective_route=lambda **kwargs: ModelRoute(provider_id="helper", model_id="helper"))
    helper = ModelHelperService(
        session=active, routes=routes, diagnostics=NullDiagnosticSink(), read_images=read_images,
        build_poke_prompt=build_poke_prompt, build_recap_prompt=build_recap_prompt,
        image_description_prompt=IMAGE_DESCRIPTION_PROMPT,
    )
    describer = None

    if configured:
        describer = helper.describe_images

    invoker = ModelInvocationService(
        session=active, diagnostics=NullDiagnosticSink(), cache=ResultCache(),
        read_images=read_images, sanitize=lambda *, text: text, prune_options=lambda **kwargs: {},
        describe_images=describer,
    )
    storage = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    persisted = storage.create(working_dir=str(object=tmp_path))
    monkeypatch.setattr(target=_retry, name="_backoff_delay", value=lambda attempt, exc: 0.0)
    state.image = image
    state.newer_image = newer_image
    state.active = active
    state.invoker = invoker
    state.storage = storage
    state.persisted = persisted
    state.sink = SimpleNamespace(emit=lambda *, event: state.events.append(event))
    return state


def contains_images(*, messages):
    """Detect image content in serialized HTTP messages"""
    return any(
        isinstance(message["content"], list)
        and any(part.get("type") == "image_url" for part in message["content"])
        for message in messages
    )


async def send(*, runtime, text, **kwargs):
    """Send through the application and HTTP transport in the selected stream mode"""
    callback = None

    if runtime.stream:
        def callback(text):
            """Consume cumulative text while exercising streaming transport"""
            return None

    return await runtime.invoker.send(text=text, on_chunk=callback, event_sink=runtime.sink, **kwargs)


@pytest.mark.parametrize(argnames="stream", argvalues=[False, True])
@pytest.mark.parametrize(argnames="status", argvalues=[400, 503])
async def test_first_image_error_calls_helper_before_transport_retry(*, monkeypatch, tmp_path, stream, status):
    """Replace rejected photos after one HTTP attempt and keep text retry policy"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=stream)
    runtime.reject_status = status
    result = await send(runtime=runtime, text="caption", images=[runtime.image])
    assert result["text"] == "answer"
    assert [request["model"] for request in runtime.requests] == ["main", "helper", "main"]
    assert contains_images(messages=runtime.requests[0]["messages"])
    assert contains_images(messages=runtime.requests[1]["messages"])
    assert runtime.requests[2]["messages"] == [{
        "role": "user", "content": "caption<image_descriptions>\na chart\n</image_descriptions>",
    }]
    assert runtime.active.image_description_cache == {str(object=runtime.image): "a chart"}
    assert not any(isinstance(event, ModelRetryScheduled) for event in runtime.events)


@pytest.mark.parametrize(argnames="body", argvalues=[
    "",
    'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call","function":{"name":"read","arguments":"{"}}]}}]}\n\n',
    'data: {"error":"upstream stream failed"}\n\n',
])
async def test_first_incomplete_photo_stream_calls_helper_without_retries(*, monkeypatch, tmp_path, body):
    """Send a failed photo stream to the image helper before any transport replay"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=True)
    runtime.image_stream_error = body
    result = await send(runtime=runtime, text="caption", images=[runtime.image])
    assert result["text"] == "answer"
    assert [request["model"] for request in runtime.requests] == ["main", "helper", "main"]
    assert not contains_images(messages=runtime.requests[-1]["messages"])
    assert runtime.active.image_description_cache == {str(object=runtime.image): "a chart"}
    assert not any(isinstance(event, ModelRetryScheduled) for event in runtime.events)


@pytest.mark.parametrize(argnames="stream", argvalues=[False, True])
@pytest.mark.parametrize(argnames="status", argvalues=[400, 401, 403, 404, 422])
async def test_unavailable_image_helper_is_not_retried_and_surfaces_its_route(*, monkeypatch, tmp_path, stream, status):
    """Surface the unavailable helper after one request without replaying the main model"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=stream)
    runtime.helper_status = status

    with pytest.raises(expected_exception=RuntimeError) as captured:
        await send(runtime=runtime, text="caption", images=[runtime.image])

    assert str(object=captured.value).startswith("Image model helper / helper failed: ")
    assert "The requested model is not available" in str(object=captured.value)
    assert "images are not supported" in str(object=captured.value.__cause__)
    assert [request["model"] for request in runtime.requests] == ["main", "helper"]
    assert runtime.requests[1].get("stream", False) is False
    assert contains_images(messages=runtime.requests[0]["messages"])
    assert contains_images(messages=runtime.requests[1]["messages"])
    assert runtime.active.image_description_cache == {}
    assert runtime.active.messages[0].additional_kwargs["image_paths"] == [str(object=runtime.image)]
    assert not any(isinstance(event, ModelRetryScheduled) for event in runtime.events)


@pytest.mark.parametrize(argnames="stream", argvalues=[False, True])
async def test_image_requests_without_helper_keep_transport_retries(*, monkeypatch, tmp_path, stream):
    """Leave existing retry behavior and original image history intact without a route"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=stream, configured=False)

    with pytest.raises(expected_exception=_RetryableStreamError, match="images are not supported"):
        await send(runtime=runtime, text="caption", images=[runtime.image])

    assert len(runtime.requests) == 7
    assert all(request == runtime.requests[0] for request in runtime.requests)
    assert runtime.active.messages[0].content == [
        {"type": "text", "text": "caption"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,b3JpZ2luYWwgcGhvdG8="}},
    ]
    assert runtime.active.image_description_cache == {}


@pytest.mark.parametrize(argnames="stream", argvalues=[False, True])
async def test_text_retry_after_image_fallback_keeps_transport_retries(*, monkeypatch, tmp_path, stream):
    """Recover transient text request failures without repeating image description"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=stream)
    runtime.text_failures = 1
    result = await send(runtime=runtime, text="caption", images=[runtime.image])
    assert result["text"] == "answer"
    assert [request["model"] for request in runtime.requests] == ["main", "helper", "main", "main"]
    assert runtime.requests[2] == runtime.requests[3]
    assert not contains_images(messages=runtime.requests[2]["messages"])
    assert len([event for event in runtime.events if isinstance(event, ModelRetryScheduled)]) == 1


@pytest.mark.parametrize(argnames="stream", argvalues=[False, True])
@pytest.mark.parametrize(argnames="branch", argvalues=["normal", "notification", "tools"])
async def test_successful_image_requests_retain_photos_for_next_round(*, monkeypatch, tmp_path, stream, branch):
    """Preserve photos and persisted text across successful user and tool requests"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=stream)
    runtime.reject_images = False
    kwargs = {}

    if branch == "notification":
        kwargs["background_notifications"] = [BackgroundTaskNotification(
            task_id="task", source_tool_call_id="call", status="done", exit_code=0,
            elapsed_seconds=1, command="pwd", cwd="/", output="done",
        )]
    elif branch == "tools":
        runtime.active.messages.append(AIMessage(content="", tool_calls=[{"id": "read-1", "name": "read", "args": {}}]))
        kwargs["tool_results"] = [{"name": "read", "output": "photo", "source_call_id": "read-1"}]

    await send(runtime=runtime, text="caption", images=[runtime.image], persist_text="saved caption", **kwargs)
    await send(runtime=runtime, text="next")
    assert [request["model"] for request in runtime.requests] == ["main", "main"]
    assert contains_images(messages=runtime.requests[0]["messages"])
    assert contains_images(messages=runtime.requests[1]["messages"])
    assert runtime.active.image_description_cache == {}
    photo_message = next(message for message in runtime.active.messages if isinstance(message.content, list))
    assert photo_message.additional_kwargs["image_paths"] == [str(object=runtime.image)]

    if branch != "tools":
        assert photo_message.content[0] == {"type": "text", "text": "saved caption"}


@pytest.mark.parametrize(argnames="stream", argvalues=[False, True])
async def test_restored_photos_are_described_in_their_original_messages(*, monkeypatch, tmp_path, stream):
    """Restore original images from disk and convert each message only after rejection"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=stream)
    runtime.persisted.add_user_message(content="old caption", attachments=[{"path": str(object=runtime.image), "is_image": True}])
    runtime.storage.save(session=runtime.persisted)
    loaded = runtime.storage.load(session_id=runtime.persisted.id)
    restore_api_session_history(session=loaded, api_session=runtime.active)
    result = await send(runtime=runtime, text="new caption", images=[runtime.newer_image])
    assert result["text"] == "answer"
    assert [request["model"] for request in runtime.requests] == ["main", "helper", "helper", "main"]
    assert runtime.requests[-1]["messages"] == [
        {"role": "user", "content": "old caption<image_descriptions>\na chart\n</image_descriptions>"},
        {"role": "user", "content": "new caption<image_descriptions>\na diagram\n</image_descriptions>"},
    ]
    assert runtime.active.image_description_cache == {
        str(object=runtime.image): "a chart", str(object=runtime.newer_image): "a diagram",
    }
    assert runtime.image.read_bytes() == b"original photo"


@pytest.mark.parametrize(argnames="continuation", argvalues=["user", "background", "mentor"])
async def test_historical_photo_description_is_saved_after_a_text_only_turn(*, monkeypatch, tmp_path, continuation):
    """Persist fallback descriptions for old attachments before history is loaded again"""
    runtime = photo_runtime(monkeypatch=monkeypatch, tmp_path=tmp_path, stream=False)
    runtime.reject_images = False
    runtime.persisted.add_user_message(content="old caption", attachments=[{"path": str(object=runtime.image), "is_image": True}])
    await send(runtime=runtime, text="old caption", images=[runtime.image])
    assert runtime.active.image_description_cache == {}
    runtime.storage.save(session=runtime.persisted)
    loaded = runtime.storage.load(session_id=runtime.persisted.id)
    assert loaded.active_messages[0].attachments == [{"path": str(object=runtime.image), "is_image": True}]
    restore_api_session_history(session=loaded, api_session=runtime.active)
    runtime.reject_images = True
    state = MagicMock()
    state.msg_num = 1
    state.session = loaded
    state.mascot_hooks = None
    state.telegram_bridge = None
    state.mentor = SimpleNamespace(model_id="mentor")
    state.mentor_task = "original task"
    state.frontend_services.settings.get.return_value = False
    state.pending_context = None
    state.mode_state = {"mode": "agent"}
    state.cur_model = "main"
    state.prompt_input.get_and_clear_images.return_value = []
    state.agent_run.model = ModelSelection(provider_id="main", model_id="main")
    state.agent_run.conversation.session = runtime.active
    state.agent_run.runtime.background.has_pending_finished.return_value = False
    state.agent_run.context.waiting_for_background = False
    state.agent_run.context.has_running_subagents.return_value = False
    state.frontend_services.sessions = runtime.storage

    async def execute_agent(*, request):
        """Execute the actual invocation with the restored image and no new attachment"""
        await send(runtime=runtime, text=request.request.text, extras="\n\n".join(request.runtime_events))

    async def execute(*, coroutine, **kwargs):
        """Save the turn before the frontend synchronizes attachment descriptions"""
        await coroutine
        runtime.storage.save(session=loaded)
        return 0, False

    state.agent_run.execute = execute_agent

    for name in ("_apply_pending_round_compress", "_maybe_auto_compress", "_evaluate_completed_mentor"):
        monkeypatch.setattr(target=turn_execution, name=name, value=AsyncMock())

    for name in ("build_status_line", "_maybe_launch_recap", "set_current_context", "set_session_terminal_title", "_set_activity_status", "_refresh_status", "create_run_presenter", "_notify_turn_done", "_print_response_separator", "_schedule_recap_output"):
        monkeypatch.setattr(target=turn_execution, name=name, value=MagicMock())

    monkeypatch.setattr(target=turn_execution, name="expand_at_references", value=lambda **kwargs: ("", "", []))
    monkeypatch.setattr(target=turn_execution, name="_run_with_interrupt", value=execute)

    if continuation == "background":
        monkeypatch.setattr(target=turn_execution, name="partition_background_results", value=lambda **kwargs: ("next", []))
        assert await turn_execution._resume_agent_for_background(state=state) is True
    elif continuation == "mentor":
        assert await turn_execution._continue_mentor_work(state=state, evaluation=SimpleNamespace(report="next")) is True
    else:
        await turn_execution._run_turn(state=state, texts=["next"], tg_bridge=None)

    reloaded = runtime.storage.load(session_id=loaded.id)
    assert reloaded.active_messages[0].attachments == [{
        "path": str(object=runtime.image), "is_image": True, "description": "a chart",
    }]
    restore_api_session_history(session=reloaded, api_session=runtime.active)
    expected = "old caption\n\n<image_descriptions>\na chart\n</image_descriptions>"

    assert runtime.active.messages[0].content == expected

    if continuation == "background":
        assert runtime.requests[-1]["messages"][-1]["content"] == (
            "[NECLI EVENT: runtime_context]\nnext\n[END NECLI EVENT]"
        )
    elif continuation == "mentor":
        assert runtime.active.messages[1].content == (
            "[NECLI EVENT: mentor_review]\n"
            "Address every finding and continue working on the user task. "
            "Do not stop until the mentor accepts the result\n\n"
            "User task:\noriginal task\n\nnext\n[END NECLI EVENT]"
        )
    assert [request["model"] for request in runtime.requests] == ["main", "main", "helper", "main"]
    assert runtime.image.read_bytes() == b"original photo"
