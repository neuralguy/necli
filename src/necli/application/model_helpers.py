from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

from necli.application.diagnostics import emit
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, HumanMessage, ToolMessage
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall
from necli.application.tools.model_schemas import model_tool_schemas
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, Failed
from necli.application.conversation import ApiSession
from necli.application.model_images import _build_multimodal_content
from necli.application.model_routes import ModelRouteResolver


class ModelHelperService:
    """Execute isolated helper requests without mutating conversation history"""

    def __init__(self, *, session: ApiSession, routes: ModelRouteResolver, diagnostics: DiagnosticSink, read_images: Callable[..., list[dict]], build_poke_prompt: Callable[..., str], build_recap_prompt: Callable[..., str], image_description_prompt: str) -> None:
        """Store the injected session, route resolver, and prompt builders"""
        self._session = session
        self._routes = routes
        self._diagnostics = diagnostics
        self._read_images = read_images
        self._build_poke_prompt = build_poke_prompt
        self._build_recap_prompt = build_recap_prompt
        self._image_description_prompt = image_description_prompt
        self._poke_tools = None

    def configure_poke_tools(self, *, catalog, executor, working_directory):
        """Bind an isolated executor for side questions"""
        self._poke_tools = (catalog, executor, Path(working_directory))

    async def _invoke(self, *, route, content: object, stream: bool = False, options: dict | None = None, event_sink: EventSink | None = None, native_messages: tuple | None = None, tools: tuple = ()) -> Completed:
        """Send one isolated user message and return its terminal completion"""
        conversation = self._session.gateway.open(
            selection=ModelSelection(provider_id=route.provider_id, model_id=route.model_id)
        )
        event = await conversation.invoke(
            request=ModelRequest(
                messages=(),
                system_prompt="",
                native_messages=native_messages or (HumanMessage(content=content),),
                metadata={"provider_tools": tools},
                generation_options=options or {},
                stream=stream,
                bill_usage=True,
                event_sink=event_sink,
            )
        )

        if isinstance(event, Failed):
            raise event.error

        if not isinstance(event, Completed):
            raise RuntimeError("Model helper request ended without a completed response")

        return event

    async def compress_history(self, compress_prompt: str, action: str) -> tuple[str, str]:
        """Generate an isolated compression summary and return its model identifier"""
        route = self._routes.effective_action_route(
            action=action,
            main_provider=self._session.provider_id,
            main_model=self._session.model_id,
        )
        emit(sink=self._diagnostics, level="info", event_name="API compress", message=f"API compress: provider={route.provider_id} model={route.model_id} prompt_chars={len(compress_prompt)}")
        started = time.monotonic()

        try:
            result = await self._invoke(
                route=route,
                content=compress_prompt,
                stream=True,
                options={"max_tokens": 16384},
            )
        except asyncio.CancelledError:
            raise
        except Exception as helper_error:
            if (route.provider_id, route.model_id) == (self._session.provider_id, self._session.model_id):
                emit(sink=self._diagnostics, level="error", event_name="API compress failed", message=f"API compress failed after {round(time.monotonic() - started, 1)}s: {type(helper_error).__name__}: {helper_error}", values={"exception": helper_error})
                raise

            emit(
                sink=self._diagnostics,
                level="warning",
                event_name="API compress helper failed",
                message=f"API compress helper failed ({route.provider_id} / {route.model_id}): {helper_error}; falling back to {self._session.provider_id} / {self._session.model_id}",
                values={"exception": helper_error},
            )
            route = ModelSelection(provider_id=self._session.provider_id, model_id=self._session.model_id)
            result = await self._invoke(
                route=route,
                content=compress_prompt,
                stream=True,
                options={"max_tokens": 16384},
            )

        text = str(result.metadata.get("text", "")).strip()
        emit(sink=self._diagnostics, level="info", event_name="API compress done", message=f"API compress done: {len(text)} chars in {round(time.monotonic() - started, 1)}s")
        return text, route.model_id

    async def recap(self, conversation_text: str) -> str:
        """Create a concise recap of a conversation transcript"""
        route = self._routes.effective_action_route(
            action="recap", main_provider=self._session.provider_id, main_model=self._session.model_id
        )
        emit(sink=self._diagnostics, level="info", event_name="API recap", message=f"API recap: provider={route.provider_id} model={route.model_id} transcript_chars={len(conversation_text)}")
        started = time.monotonic()

        try:
            result = await self._invoke(route=route, content=self._build_recap_prompt(conversation_text=conversation_text))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            emit(sink=self._diagnostics, level="error", event_name="API recap failed", message=f"API recap failed after {round(time.monotonic() - started, 1)}s: {type(error).__name__}: {error}", values={"exception": error})
            raise

        text = str(result.metadata.get("text", "")).strip()
        emit(sink=self._diagnostics, level="info", event_name="API recap done", message=f"API recap done: {len(text)} chars in {round(time.monotonic() - started, 1)}s")
        return text

    async def poke(self, question: str, context_block: str = "", *, event_sink: EventSink | None = None) -> tuple[str, str]:
        """Create a mascot reply and remove a leading emotion tag"""
        route = self._routes.effective_action_route(
            action="poke", main_provider=self._session.provider_id, main_model=self._session.model_id
        )
        emit(sink=self._diagnostics, level="info", event_name="API poke", message=f"API poke: provider={route.provider_id} model={route.model_id}")
        prompt = self._build_poke_prompt(question=question, context_block=context_block)
        allowed = {"read", "grep", "shell", "web_search", "web_fetch"}
        descriptors = ()

        if self._poke_tools is not None:
            catalog, executor, working_directory = self._poke_tools
            descriptors = tuple(d for d in catalog.descriptors(mode=AgentMode.AGENT) if d.name in allowed)

        available = {d.name for d in descriptors}
        result = await self._invoke(
            route=route, content=prompt, options={"max_tokens": 500}, event_sink=event_sink,
            tools=tuple(model_tool_schemas(descriptors=descriptors)),
        )
        calls = list(result.metadata.get("tool_calls", ()) or ())

        if calls:
            messages = [
                HumanMessage(content=prompt),
                AIMessage(
                    content=result.metadata.get("text", ""), tool_calls=calls,
                    additional_kwargs={"reasoning_content": result.metadata.get("reasoning_content", "")},
                ),
            ]

            for index, raw in enumerate(calls):
                name = raw.get("name", "")
                args = raw.get("args")

                if index >= 5:
                    output = "[error] Maximum of five tool calls per /poke."
                elif name not in available:
                    output = f"[error] Tool '{name}' is not available for /poke."
                elif not isinstance(args, dict):
                    output = "[error] Invalid tool arguments."
                else:
                    command = name

                    if name == "shell":
                        command = args.get("command", "")

                    call = ToolCall(tool_name=name, command=command, args=dict(args), id=raw.get("id") or "")

                    try:
                        outcome = await executor.execute(call=call, working_directory=working_directory)
                        output = outcome.output

                        if outcome.status == "error":
                            output = f"[error exit={outcome.exit_code}]\n{output}"
                    except Exception as error:
                        output = f"[error] {type(error).__name__}: {error}"

                messages.append(ToolMessage(content=output, tool_call_id=raw.get("id") or "", name=name))

            result = await self._invoke(route=route, content=prompt, native_messages=tuple(messages), options={"max_tokens": 500}, event_sink=event_sink)

            if result.metadata.get("tool_calls"):
                raise RuntimeError("/poke final response attempted additional tool calls")

        text = str(result.metadata.get("text", "")).strip()
        emotion = "neutral"

        for tag in ("happy", "sad", "surprised", "wink", "neutral"):
            prefix = f"[{tag}]"

            if text.lower().startswith(prefix):
                emotion = tag
                text = text[len(prefix):].lstrip()
                break

        return emotion, text

    async def extract_memory(self, prompt: str) -> str:
        """Request raw long-term memory extraction output"""
        route = self._routes.effective_route(
            kind="helper", main_provider=self._session.provider_id, main_model=self._session.model_id
        )
        emit(sink=self._diagnostics, level="info", event_name="API memory-extract", message=f"API memory-extract: provider={route.provider_id} model={route.model_id} prompt_chars={len(prompt)}")
        started = time.monotonic()

        try:
            result = await self._invoke(route=route, content=prompt)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            emit(sink=self._diagnostics, level="error", event_name="API memory-extract failed", message=f"API memory-extract failed after {round(time.monotonic() - started, 1)}s: {type(error).__name__}: {error}", values={"exception": error})
            raise

        text = str(result.metadata.get("text", "")).strip()
        emit(sink=self._diagnostics, level="info", event_name="API memory-extract done", message=f"API memory-extract done: {len(text)} chars in {round(time.monotonic() - started, 1)}s")
        return text

    async def insights(self, prompt: str, schema: dict | None = None) -> str:
        """Request raw insights output with an optional JSON schema"""
        route = self._routes.effective_action_route(
            action="insights", main_provider=self._session.provider_id, main_model=self._session.model_id
        )
        response_format = None

        if schema is not None:
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": "insights_analysis", "strict": True, "schema": schema},
            }

        emit(sink=self._diagnostics, level="info", event_name="API insights", message=f"API insights: provider={route.provider_id} model={route.model_id} prompt_chars={len(prompt)} structured={response_format is not None}")
        started = time.monotonic()

        options = {}

        if response_format is not None:
            options["response_format"] = response_format

        try:
            result = await self._invoke(route=route, content=prompt, options=options)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if response_format is None or not _structured_output_rejected(error):
                emit(sink=self._diagnostics, level="error", event_name="API insights failed", message=f"API insights failed after {round(time.monotonic() - started, 1)}s: {type(error).__name__}: {error}", values={"exception": error})
                raise

            emit(sink=self._diagnostics, level="warning", event_name="API insights retry", message=f"API insights: response_format rejected ({type(error).__name__}), retrying without it", values={"exception": error})

            try:
                result = await self._invoke(route=route, content=prompt)
            except asyncio.CancelledError:
                raise
            except Exception as retry_error:
                emit(sink=self._diagnostics, level="error", event_name="API insights failed", message=f"API insights failed after {round(time.monotonic() - started, 1)}s: {type(retry_error).__name__}: {retry_error}", values={"exception": retry_error})
                raise

        text = str(result.metadata.get("text", "")).strip()
        emit(sink=self._diagnostics, level="info", event_name="API insights done", message=f"API insights done: {len(text)} chars in {round(time.monotonic() - started, 1)}s")
        return text

    async def describe_images(self, image_paths: list) -> str:
        """Describe readable images through the configured image model"""
        route = self._routes.effective_route(
            kind="image", main_provider=self._session.provider_id, main_model=self._session.model_id
        )
        content = _build_multimodal_content(text=self._image_description_prompt, image_paths=image_paths, read_images=self._read_images)

        if not any(part.get("type") == "image_url" for part in content):
            return "[No readable images were available for description.]"

        emit(sink=self._diagnostics, level="info", event_name="API image description", message=f"API image description: provider={route.provider_id} model={route.model_id} images={len(image_paths)}")
        result = await self._invoke(route=route, content=content)
        return str(result.metadata.get("text", "")).strip()


def _structured_output_rejected(exc: Exception) -> bool:
    """Identify provider errors indicating that JSON-schema output is unsupported"""
    message = str(exc).lower()
    return (
        "response_format" in message
        or "json_schema" in message
        or "structured output" in message
        or (isinstance(exc, TypeError) and "response_format" in message)
    )
