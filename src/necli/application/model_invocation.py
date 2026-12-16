from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from contextlib import aclosing, nullcontext
from pathlib import Path

from necli.application.agent.turn import current_agent_turn
from necli.application.context_pruner import prune_messages
from necli.application.conversation import ApiSession
from necli.application.diagnostics import correlate, emit, transcript_agent, transcript_user
from necli.application.history_mapper import (
    _pending_native_tool_calls,
    build_native_tool_messages,
    close_pending_native_tool_calls,
)
from necli.application.model_images import _build_multimodal_content, replace_images_with_text
from necli.application.prompts.runtime_events import (
    event_user_message,
    format_runtime_event,
    is_runtime_event,
    runtime_user_message,
)
from necli.core.model_mapper import map_model_message, map_token_usage
from necli.core.models.agent import ModelSelection
from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.provider_messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import (
    Completed,
    Failed,
    ReasoningDelta,
    TextDelta,
    ToolCallDelta,
    UsageUpdate,
)
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.model import ModelGateway
from necli.core.ports.result_cache import ResultCachePort


def _background_notification_message(*, notification: BackgroundTaskNotification, cache: ResultCachePort) -> HumanMessage:
    """Format a synthetic background event without treating it as user approval"""
    output_ref = cache.store(text=notification.output)
    preview = notification.output[-4096:]
    summary = f'Background command "{notification.command}" {notification.status} with exit code {notification.exit_code}'
    content = format_runtime_event("background_task", "\n".join((
        f"Task: {notification.task_id}",
        f"Tool call: {notification.source_tool_call_id}",
        f"Status: {notification.status}",
        f"Exit code: {notification.exit_code}",
        f"Command: {notification.command}",
        f"Working directory: {notification.cwd}",
        f"Output reference: {output_ref} (expand_tool_result)",
        f"Output truncated: {len(preview) < len(notification.output)}",
        f"Summary: {summary}",
        f"Output preview:\n{preview}",
    )))
    return event_user_message(content)


def _without_external_changes(text: str) -> str:
    """Remove complete one-turn external file notices from persisted text"""
    start_marker = "[NECLI EVENT: external_file_changes]\n"
    end_marker = "\n[END NECLI EVENT]"

    while True:
        start = text.find(start_marker)

        if start < 0 or (start > 0 and text[start - 1] != "\n"):
            return text

        end = text.find(end_marker, start + len(start_marker))

        if end < 0:
            return text

        end += len(end_marker)

        if end < len(text) and text[end] != "\n":
            return text

        text = f"{text[:start]}{text[end:]}".strip()


async def _prune_history(*, session: ApiSession, messages: list, capabilities, diagnostics: DiagnosticSink, prune_options: Callable[..., dict]) -> tuple[list, dict]:
    """Prune neutral request messages and persist identity-matched history replacements"""
    options = prune_options(capabilities=capabilities)

    if not options:
        return messages, {}

    pruned, stats = await asyncio.to_thread(
        prune_messages,
        messages=messages,
        diagnostics=diagnostics,
        **options,
    )

    if len(messages) != len(pruned):
        raise RuntimeError("Context pruning changed the conversation message count")

    replacements = {id(old): new for old, new in zip(messages, pruned, strict=True) if new is not old}
    session.messages[:] = [replacements.get(id(message), message) for message in session.messages]
    return pruned, stats


class ModelInvocationService:
    """Prepare model requests and persist responses independently of provider transport"""

    def __init__(self, *, session: ApiSession, diagnostics: DiagnosticSink, cache: ResultCachePort, read_images: Callable[..., list[dict]], sanitize: Callable[..., str], prune_options: Callable[..., dict], describe_images: Callable[[list], Awaitable[str]] | None = None, image_mode: str = "fallback", owns_cache: bool = False) -> None:
        """Store conversation state and explicit request preparation collaborators"""
        self._session = session
        self._diagnostics = diagnostics
        self._cache = cache
        self._owns_cache = owns_cache
        self._read_images = read_images
        self._session.read_images = read_images
        self._sanitize = sanitize
        self._prune_options = prune_options
        self._describe_images = describe_images
        self._image_mode = image_mode

    def close(self) -> None:
        """Release the result storage owned by this invocation service"""
        if self._owns_cache:
            self._cache.close()

    async def send(self, *, text: str | None, system_prompt: str = "", on_chunk: Callable | None = None, tools: list[dict] | None = None, images: list | None = None, on_reasoning_chunk: Callable | None = None, on_tool_chunk: Callable | None = None, tool_results: list[dict] | None = None, extras: str | None = None, background_notifications: list | None = None, result_cache: ResultCachePort | None = None, persist_text: str | None = None, model: str | None = None, generation_options: dict | None = None, event_sink: EventSink | None = None) -> dict:
        """Execute a model round preserving native history, images and partial responses"""
        session = self._session
        request_id = session.request_count + 1
        session.request_count = request_id
        correlate(sink=self._diagnostics, values={"request": request_id})

        if tool_results is None:
            transcript_user(sink=self._diagnostics, payload=text or "", request_id=request_id)

        selection = session.selection
        provider_id = selection.provider_id
        selected_model = model or selection.model_id
        conversation = session.gateway.open(selection=ModelSelection(provider_id=provider_id, model_id=selected_model))
        emit(sink=self._diagnostics, level="info", event_name="api.request.start", values={"provider": provider_id, "model": selected_model, "request": request_id, "preview": (text or "")[:2000]})
        description_block = ""
        images = [str(object=Path(path)) for path in images or []]

        if images and self._describe_images is not None and self._image_mode == "all":
            description = await self._describe_images(images)
            description_block = f"<image_descriptions>\n{description}\n</image_descriptions>"

            for path in images:
                session.image_description_cache[str(Path(path))] = description

        messages = list(session.messages)

        if system_prompt:
            messages.insert(0, SystemMessage(content=system_prompt))

        pending = _pending_native_tool_calls(messages=messages)
        results = []

        if result_cache is None:
            result_cache = self._cache

        notifications = [_background_notification_message(notification=notification, cache=result_cache) for notification in background_notifications or []]
        image_message = None
        image_parts = []

        if pending and tool_results is not None:
            results = build_native_tool_messages(pending_calls=pending, tool_results=tool_results)
            messages.extend(results)
            messages.extend(notifications)

            if description_block:
                image_message = HumanMessage(content=description_block, additional_kwargs={"synthetic": True})
                messages.append(image_message)
            elif images:
                image_parts = _build_multimodal_content(text="", image_paths=images, read_images=self._read_images)

                if any(part.get("type") == "image_url" for part in image_parts):
                    image_message = HumanMessage(content=image_parts, additional_kwargs={"synthetic": True, "image_paths": images})
                    messages.append(image_message)

        elif tool_results:
            raise RuntimeError("Received tool results without pending native tool calls; the session/tool-call history is inconsistent.")
        else:
            messages.extend(notifications)

            if description_block:
                request_text = "\n\n".join(part for part in (text or "", description_block) if part)
                messages.append(HumanMessage(content=request_text))
            elif images:
                image_parts = _build_multimodal_content(text=text or "", image_paths=images, read_images=self._read_images)
                messages.append(HumanMessage(content=image_parts, additional_kwargs={"image_paths": images}))
            elif text and text.strip():
                messages.append(event_user_message(text) if is_runtime_event(text) else HumanMessage(content=text))

        if extras and extras.strip():
            # All runtime-originated context uses the same synthetic user envelope.
            messages.append(
                event_user_message(extras) if is_runtime_event(extras)
                else runtime_user_message("runtime_context", extras)
            )

        if results:
            session.messages.extend(results)
            session.messages.extend(notifications)

            if image_message is not None:
                session.messages.append(image_message)

        else:
            session.messages.extend(notifications)
            history_text = text or ""

            if persist_text is not None:
                history_text = persist_text

            history_text = _without_external_changes(text=history_text)

            if description_block:
                history_text = "\n\n".join(part for part in (history_text, description_block) if part)

            if image_parts and any(part.get("type") == "image_url" for part in image_parts):
                history_parts = [part for part in image_parts if part.get("type") != "text"]

                if history_text:
                    history_parts.insert(0, {"type": "text", "text": history_text})

                session.messages.append(HumanMessage(content=history_parts, additional_kwargs={"synthetic": True, "image_paths": images}))
            elif history_text:
                session.add_user(content=history_text, synthetic=is_runtime_event(history_text))

        messages, prune_stats = await _prune_history(session=session, messages=messages, capabilities=conversation.capabilities, diagnostics=self._diagnostics, prune_options=self._prune_options)
        image_messages = [
            message for message in messages
            if isinstance(message.content, list)
            and any(part.get("type") == "image_url" for part in message.content)
        ]
        image_fallback = self._image_mode == "fallback" and bool(image_messages) and self._describe_images is not None
        raw_text = ""
        reasoning = ""

        async def execute() -> dict:
            """Consume transport events while forwarding cumulative callback updates"""
            nonlocal raw_text, reasoning
            turn = current_agent_turn()
            routing_state = None

            if turn is not None:
                routing_state = turn.routing_state

            request = ModelRequest(messages=(), system_prompt="", native_messages=tuple(messages), metadata={"provider_tools": tools or []}, generation_options=generation_options or {}, stream=on_chunk is not None, bill_usage=True, retry_on_error=not image_fallback, event_sink=event_sink, routing_state=routing_state)

            async with aclosing(thing=conversation.events(request=request)) as events:
                async for event in events:
                    callback = None
                    value = None

                    if isinstance(event, TextDelta):
                        raw_text = event.text
                        callback = on_chunk
                        value = raw_text
                    elif isinstance(event, ReasoningDelta):
                        reasoning = event.text
                        callback = on_reasoning_chunk
                        value = reasoning
                    elif isinstance(event, ToolCallDelta):
                        callback = on_tool_chunk
                        value = [{"index": event.index, "id": event.id, "name": event.name, "args": event.args_chunk, "reset": event.reset, "confirmed": event.confirmed}]
                    elif isinstance(event, Completed):
                        return dict(event.metadata)
                    elif isinstance(event, Failed):
                        raise event.error

                    if callback is not None:
                        delivered = callback(value)

                        if inspect.isawaitable(object=delivered):
                            await delivered

            raise RuntimeError("Model conversation ended without a terminal response")

        try:
            try:
                result = await execute()
            except Exception as error:
                if not image_fallback:
                    raise

                emit(sink=self._diagnostics, level="info", event_name="API image fallback", message="API image fallback: describing images for a text-only retry")

                try:
                    for message in image_messages:
                        image_paths = message.additional_kwargs["image_paths"]
                        description = await self._describe_images(image_paths)
                        description_block = f"<image_descriptions>\n{description}\n</image_descriptions>"
                        matching_history = [
                            historical for historical in session.messages
                            if historical.additional_kwargs.get("image_paths") == image_paths
                        ]
                        replace_images_with_text(messages=[message, *matching_history], replacement=description_block)

                        for path in image_paths:
                            session.image_description_cache[path] = description

                except Exception as helper_error:
                    emit(sink=self._diagnostics, level="warning", event_name="API image fallback", message=f"API image fallback: image description failed: {type(helper_error).__name__}: {helper_error}", values={"exception": helper_error})
                    raise helper_error from error

                image_fallback = False
                raw_text = ""
                reasoning = ""
                result = await execute()

        except asyncio.CancelledError:
            partial = self._sanitize(text=raw_text).strip()

            if partial and session.selection is selection:
                session.add_assistant(content=partial)
                session.add_user(
                    content=format_runtime_event("response_interrupted", "Interrupted by user"),
                    synthetic=True,
                )
            raise
        except Exception as error:
            partial = self._sanitize(text=raw_text)

            if not partial.strip():
                partial = f"[Error: {type(error).__name__}]"

            session.add_assistant(content=partial, reasoning_content=reasoning)
            raise

        raw_text = str(result.get("raw_text", result.get("text", raw_text)))
        reasoning = str(result.get("reasoning_content", reasoning))
        session.add_assistant(content=self._sanitize(text=raw_text), tool_calls=result.get("tool_calls") or None, reasoning_content=reasoning)
        usage = result.get("usage") or {}
        transcript_agent(sink=self._diagnostics, payload=raw_text, cache_tokens=int(usage.get("cache_read") or 0), input_tokens=int(usage.get("input") or 0), tools_num=len(result.get("tool_calls") or []), request_id=request_id, provider=provider_id, model=selected_model)

        result.setdefault("text", raw_text)
        result.setdefault("raw_text", raw_text)
        result.setdefault("tool_calls", [])
        result.setdefault("reasoning_content", reasoning)
        result.setdefault("usage", {})
        result.setdefault("finish_reason", None)
        result.setdefault("stream_incomplete", False)
        result["autoprune"] = prune_stats.get("features", {})
        emit(sink=self._diagnostics, level="info", event_name="api.request.complete", values={"provider": provider_id, "model": selected_model, "request": request_id})
        return result


class ApplicationModelConversation:
    """Adapt canonical requests and lifecycle to application invocation"""

    def __init__(self, *, session: ApiSession, invoker: ModelInvocationService, schema_provider: Callable[..., list[dict]]) -> None:
        """Store explicit conversation state, request invoker and schema projection"""
        self._session = session
        self._invoker = invoker
        self._schema_provider = schema_provider

    @property
    def selection(self) -> ModelSelection:
        """Return the selection owned by application conversation state"""
        return self._session.selection

    @property
    def capabilities(self):
        """Return immutable capabilities of the current session model"""
        return self._session.capabilities

    @property
    def session(self) -> ApiSession:
        """Return application conversation state"""
        return self._session

    def activate(self) -> nullcontext:
        """Expose this conversation to lifecycle consumers without ambient binding"""
        return nullcontext(self)

    def reset(self) -> None:
        """Clear application conversation history"""
        self._session.messages.clear()

    def close_pending_calls(self, reason: str) -> int:
        """Complete pending call-result pairs in this application session"""
        return close_pending_native_tool_calls(api_session=self._session, reason=reason)

    def record_tool_results(self, *, results: tuple[dict, ...]) -> None:
        """Close the terminal native tool batch with its actual results"""
        pending = _pending_native_tool_calls(messages=self._session.messages)
        self._session.messages.extend(build_native_tool_messages(pending_calls=pending, tool_results=list(results)))

    async def events(self, *, request: ModelRequest):
        """Stream callbacks and terminal metadata from the application invocation service"""
        queue = asyncio.Queue()
        finished = object()
        closing = False

        async def on_text(value: str) -> None:
            """Forward cumulative text with consumer backpressure"""
            consumed = asyncio.get_running_loop().create_future()
            queue.put_nowait((TextDelta(text=value), consumed))

            if not closing:
                await consumed

        def on_reasoning(value: str) -> None:
            """Forward cumulative reasoning updates"""
            queue.put_nowait(ReasoningDelta(text=value))

        def on_tools(value: list) -> None:
            """Forward native tool fragments without changing their identity"""
            for tool in value:
                queue.put_nowait(ToolCallDelta(index=tool.get("index", 0), id=tool.get("id") or "", name=tool.get("name") or "", args_chunk=tool.get("args") or "", reset=tool.get("reset", False), confirmed=tool.get("confirmed", False)))

        async def produce() -> None:
            """Prepare canonical input and invoke the application service"""
            try:
                text = ""

                incoming = list(request.messages)

                if incoming and incoming[-1].role == "user":
                    text = incoming.pop().content

                # Native tool results must immediately follow their assistant tool calls.
                # Defer runtime notices until after those results instead of inserting
                # synthetic user turns between the call and its result.
                deferred_events = []
                if request.tool_results:
                    deferred_events = [m.content for m in incoming if m.role == "user" and is_runtime_event(m.content)]
                    incoming = [m for m in incoming if not (m.role == "user" and is_runtime_event(m.content))]

                for message in incoming:
                    if message.role == "user":
                        native = event_user_message(message.content) if is_runtime_event(message.content) else HumanMessage(content=message.content)
                    elif message.role == "assistant":
                        native = AIMessage(content=message.content, tool_calls=[{"id": call.id, "name": call.tool_name, "args": call.args} for call in message.tool_calls])
                    elif message.role == "system":
                        native = SystemMessage(content=message.content)
                    elif message.role == "tool":
                        native = ToolMessage(content=message.content, tool_call_id=message.tool_call_id, name=message.name)
                    else:
                        raise ValueError(f"Unsupported model message role: {message.role}")

                    self._session.messages.append(native)

                tools = self._schema_provider(descriptors=request.tools)

                parameters = dict(request.generation_options)

                for name in ("temperature", "max_tokens", "top_p"):
                    value = getattr(request.parameters, name)

                    if value is not None:
                        parameters[name] = value

                extras = request.extras or None
                if deferred_events:
                    extras = "\n\n".join([*deferred_events, *([extras] if extras else [])])
                callback = None

                if request.stream:
                    callback = on_text

                result = await self._invoker.send(text=text, system_prompt=request.system_prompt, on_chunk=callback, on_reasoning_chunk=on_reasoning, on_tool_chunk=on_tools, tools=tools, images=[image.path for image in request.images], tool_results=list(request.tool_results) or None, extras=extras, background_notifications=list(request.background_notifications) or None, result_cache=request.result_cache, persist_text=request.persist_text, generation_options=parameters, event_sink=request.event_sink)
                usage = map_token_usage(value=result.get("usage") or {})
                queue.put_nowait(UsageUpdate(usage=usage))
                queue.put_nowait(Completed(message=map_model_message(result=result), stop_reason=result.get("finish_reason") or "", usage=usage, metadata=result))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                queue.put_nowait(Failed(error=error))
            finally:
                queue.put_nowait(finished)

        producer = asyncio.create_task(coro=produce())

        try:
            while True:
                event = await queue.get()

                if event is finished:
                    break

                if isinstance(event, tuple):
                    update, consumed = event
                    yield update
                    consumed.set_result(None)
                else:
                    yield event

            await producer
        finally:
            closing = True

            if not producer.done():
                producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)

    async def invoke(self, *, request: ModelRequest):
        """Consume application events until a terminal response"""
        async with aclosing(thing=self.events(request=request)) as events:
            async for event in events:
                if isinstance(event, (Completed, Failed)):
                    return event

        raise RuntimeError("Model conversation ended without a terminal response")

    async def close(self) -> None:
        """Complete pending calls and release the invocation result storage"""
        try:
            self.close_pending_calls(reason="conversation closed")
        finally:
            self._invoker.close()


class ApplicationModelGateway:
    """Open application conversations over injected transport and routing"""

    def __init__(self, *, gateway: ModelGateway, invoker_factory: Callable[..., ModelInvocationService], schema_provider: Callable[..., list[dict]]) -> None:
        """Store transport and explicitly composed request preparation factories"""
        self.gateway = gateway
        self._invoker_factory = invoker_factory
        self._schema_provider = schema_provider

    def open(self, *, selection: ModelSelection) -> ApplicationModelConversation:
        """Create application conversation state for the selected model"""
        session = ApiSession(provider_id=selection.provider_id, model_id=selection.model_id, gateway=self.gateway)
        session.selection = selection
        return ApplicationModelConversation(session=session, invoker=self._invoker_factory(session=session), schema_provider=self._schema_provider)

    async def close(self) -> None:
        """Close injected transport resources"""
        await self.gateway.close()
