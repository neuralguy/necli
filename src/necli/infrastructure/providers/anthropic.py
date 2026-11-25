from __future__ import annotations

import codecs
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from typing import Any, cast

# aiohttp is a genuinely optional transport, not a dependency of default httpx.
try:
    import aiohttp
except ImportError:
    aiohttp = None

from necli.application.model_request_scope import current_model_request_scope, network_timeout
from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.core.models.provider_messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from necli.infrastructure.configuration.logger import api_raw_enabled, log_api_raw, logger
from necli.infrastructure.providers.base import (
    BaseProvider,
    _finish_http_body,
    _RetryableStreamError,
)
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.stream_response import finalize_anthropic_stream
from necli.infrastructure.providers.tool_schemas import _tools_for_model

_AIOHTTP_AVAILABLE = aiohttp is not None


_ANTHROPIC_VERSION = "2023-06-01"


class AnthropicProvider(BaseProvider):
    """HTTP-провайдер для Anthropic messages API."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._base_url: str = "https://api.anthropic.com"
        self._extra_headers: dict[str, str] = {}
        self._append_query: str = ""
        self._session_id_header: str = ""
        self._billing_header: str = ""  # вставляется первым блоком в system
        self._inject_metadata: dict = {}  # мёрджится в params["metadata"]
        self._use_aiohttp: bool = False  # обход httpx TLS fingerprint блокировки
        # Некоторые шлюзы выбрасывают клиентский `system` и подставляют
        # собственный. До модели доходят только `messages`/`tools`. Для таких
        # провайдеров системник надо доставлять первым user-сообщением.
        self._system_as_first_message: bool = False
        self._use_bearer_auth: bool = False
        # Шлюзы могут использовать session id (header/metadata) для истории
        # и группировки кэша. Держим его стабильным на инстанс провайдера:
        # случайное значение на запрос выглядит апстриму как новый разговор.
        self._stable_session_id: str = str(uuid.uuid4())

    def _get_api_key(self) -> str:
        return super()._get_api_key()

    def refresh_credentials(self) -> None:
        """Reload credentials and bearer mode so edited keys apply without restart"""

        super().refresh_credentials()

        if self._provider_id == "anthropic":
            auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()

            if auth_token:
                self._use_bearer_auth = True
            else:
                self._use_bearer_auth = False

    def _build_request_url(self) -> str:
        """Build the Anthropic Messages endpoint with the configured query string."""
        url = f"{self._base_url.rstrip('/')}/v1/messages"
        if self._append_query:
            url = f"{url}?{self._append_query}"
        return url

    def _get_headers(self) -> dict[str, str]:
        api_key = self._get_api_key()
        headers: dict[str, str] = {
            "anthropic-version": _ANTHROPIC_VERSION,
            "anthropic-beta": "prompt-caching-2024-07-31",
            "Content-Type": "application/json",
        }
        if api_key.startswith("sk-") and not self._use_bearer_auth:
            headers["x-api-key"] = api_key
        elif self._use_bearer_auth:
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            headers["x-api-key"] = api_key
        if self._extra_headers:
            headers.update(self._extra_headers)
        if self._session_id_header:
            headers[self._session_id_header] = self._stable_session_id
        return headers

    def _convert_messages_anthropic(
        self,
        messages: list[BaseMessage],
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Convert history into native messages without empty text blocks"""
        system_parts: list[str] = []
        out: list[dict] = []

        for msg in messages:
            if isinstance(msg, SystemMessage):
                if isinstance(msg.content, str):
                    system_parts.append(msg.content)
                continue

            if isinstance(msg, HumanMessage):
                blocks = self._to_content_blocks(content=msg.content)

                if blocks:
                    out.append({"role": "user", "content": blocks})

                continue

            if isinstance(msg, AIMessage):
                blocks: list[dict] = []
                content = msg.content
                if isinstance(content, str) and content:
                    blocks.append({"type": "text", "text": content})
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, str) and part:
                            blocks.append({"type": "text", "text": part})
                        elif isinstance(part, dict) and part.get("type") == "text" and part.get("text"):
                            blocks.append({"type": "text", "text": part["text"]})
                for tc in msg.tool_calls or []:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.get("id") or "",
                            "name": tc.get("name") or "",
                            "input": tc.get("args") or {},
                        }
                    )
                if blocks:
                    out.append({"role": "assistant", "content": blocks})

                continue

            if isinstance(msg, ToolMessage):
                content_str = (
                    msg.content if isinstance(msg.content, str) else json.dumps(msg.content)
                )
                out.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg.tool_call_id,
                                "content": content_str,
                            }
                        ],
                    }
                )
                continue

            blocks = self._to_content_blocks(content=str(msg.content))

            if blocks:
                out.append({"role": "user", "content": blocks})

        system_prompt = "\n\n".join(p for p in system_parts if p) or None
        return system_prompt, out

    @staticmethod
    def _to_content_blocks(content: Any) -> list[dict]:
        """Convert user content without producing empty text blocks"""
        if isinstance(content, str):
            if content:
                return [{"type": "text", "text": content}]

            return []

        if isinstance(content, list):
            blocks: list[dict] = []
            for part in content:
                if isinstance(part, str) and part:
                    blocks.append({"type": "text", "text": part})
                elif isinstance(part, dict):
                    ptype = part.get("type")
                    if ptype == "text":
                        if part.get("text"):
                            blocks.append({"type": "text", "text": part["text"]})

                    elif ptype == "image_url":
                        url = (part.get("image_url") or {}).get("url", "")
                        if url.startswith("data:"):
                            try:
                                header, b64 = url.split(",", 1)
                                media = header.split(";")[0].replace("data:", "") or "image/png"
                                blocks.append(
                                    {
                                        "type": "image",
                                        "source": {
                                            "type": "base64",
                                            "media_type": media,
                                            "data": b64,
                                        },
                                    }
                                )
                            except ValueError:
                                continue
                        else:
                            blocks.append(
                                {
                                    "type": "image",
                                    "source": {"type": "url", "url": url},
                                }
                            )
            return blocks
        return [{"type": "text", "text": str(content)}]

    @staticmethod
    def _convert_tools_to_anthropic(tools: list[dict]) -> list[dict]:
        """OpenAI tool schema -> Anthropic tool schema."""
        out = []
        for t in tools or []:
            fn = t.get("function") or t
            name = fn.get("name") or ""
            if not name:
                continue
            out.append(
                {
                    "name": name,
                    "description": fn.get("description", "") or "",
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        return out

    @staticmethod
    def _map_tool_choice(choice: Any) -> dict | None:
        """OpenAI-стиль tool_choice -> Anthropic. None == не слать tool_choice."""
        if choice == "auto":
            return {"type": "auto"}
        if choice in ("any", "required"):
            return {"type": "any"}
        if isinstance(choice, str) and choice not in (
            "auto",
            "any",
            "none",
            "required",
        ):
            return {"type": "tool", "name": choice}
        return None

    def _inject_extra_metadata(self, params: dict[str, Any]) -> None:
        """Мёрджит _inject_metadata в params['metadata'].

        Если в inject_metadata есть ключ 'user_id' содержащий JSON со строкой
        'session_id' == "" — подставляет новый UUID (сессия должна быть непустой).
        """
        if not self._inject_metadata:
            return
        extra = dict(self._inject_metadata)
        # Динамически заполняем session_id если пустой. Должен быть стабильным
        # внутри ApiSession: шлюз использует его для группировки истории/кэша.
        user_id_str = extra.get("user_id", "")
        if user_id_str:
            try:
                uid = json.loads(user_id_str)
                if isinstance(uid, dict) and not uid.get("session_id"):
                    uid["session_id"] = self._stable_session_id
                    extra["user_id"] = json.dumps(uid)
            except (json.JSONDecodeError, TypeError):
                pass
        existing = params.get("metadata") or {}
        params["metadata"] = {**extra, **existing}

    def _inject_billing_header(self, params: dict[str, Any]) -> None:
        """Вставляет billing header первым блоком в system."""
        if not self._billing_header:
            return
        billing_block = {"type": "text", "text": self._billing_header}
        system = params.get("system")
        if system is None:
            params["system"] = [billing_block]
        elif isinstance(system, str):
            params["system"] = [billing_block, {"type": "text", "text": system}]
        elif isinstance(system, list):
            params["system"] = [billing_block, *system]

    def _apply_system_as_message(
        self,
        system_prompt: str | None,
        msgs: list[dict[str, Any]],
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Move the system prompt into the first user message"""

        if not system_prompt:
            return None, msgs

        system_block = {"type": "text", "text": system_prompt}
        updated = [dict(message) for message in msgs]

        if updated and updated[0].get("role") == "user":
            content = updated[0].get("content")

            if isinstance(content, list):
                updated[0]["content"] = [system_block, *content]
            else:
                updated[0]["content"] = [
                    system_block,
                    {"type": "text", "text": str(content)},
                ]
        else:
            updated.insert(0, {"role": "user", "content": [system_block]})

        return None, updated

    def _build_params_anthropic(self, **kwargs: Any) -> dict[str, Any]:
        """Build native generation parameters with optional reasoning effort"""
        max_tokens = kwargs.get("max_tokens", self.max_tokens) or 4096
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": int(max_tokens),
        }
        temperature = kwargs.get("temperature", self.temperature)
        if temperature is not None:
            params["temperature"] = temperature

        effort = kwargs.get("reasoning_effort", self.reasoning_effort)

        if effort and effort != "default":
            params["output_config"] = {"effort": effort}

        return params

    def _apply_cache_control(self, params: dict[str, Any]) -> None:
        """Расставляет cache_control breakpoints для prompt caching.

        Anthropic cache — prefix-match. В multi-turn режиме нельзя тратить все
        message-breakpoints на самый свежий хвост: текущий user/tool-result и
        только что появившийся assistant-turn ещё не существовали в прошлом
        запросе, поэтому read-hit по ним невозможен. Если из-за tools+system они
        съедают весь лимит из 4 marker'ов, API откатывается к маленькому
        tools/system hit (~2K) — ровно то самое чередование.

        Поэтому порядок такой:
          1. system — стабильный fallback. Он уже покрывает tools→system prefix,
             поэтому отдельный marker на tools обычно только крадёт слот.
          2. старые history-boundaries, пропуская два последних сообщения.
          3. если остался слот — последний message как write-for-next-turn.
        """
        if not self._prompt_cache_enabled:
            return

        mark: dict[str, str] = {"type": "ephemeral"}
        used = 0
        max_marks = 4

        def mark_block(block: dict[str, Any]) -> bool:
            nonlocal used
            if used >= max_marks:
                return False
            block["cache_control"] = {"type": "ephemeral"}
            used += 1
            return True

        def mark_message(msg: Any) -> bool:
            if used >= max_marks or not isinstance(msg, dict):
                return False
            blocks = msg.get("content")
            if isinstance(blocks, str) and blocks:
                blocks = [{"type": "text", "text": blocks}]
                msg["content"] = blocks
            if not isinstance(blocks, list) or not blocks:
                return False
            for blk in reversed(blocks):
                if isinstance(blk, dict):
                    return mark_block(cast(dict[str, Any], blk))
            return False

        system = params.get("system")
        if isinstance(system, str) and system:
            params["system"] = [{"type": "text", "text": system, "cache_control": mark}]
            used += 1
        elif isinstance(system, list) and system:
            last = system[-1]
            if isinstance(last, dict):
                mark_block(last)

        msgs = params.get("messages")
        if not isinstance(msgs, list) or not msgs:
            return

        # Read-hit candidates: boundaries that were already present in the
        # previous request. Skip current tail and the immediately previous model
        # turn; those are commonly new prefixes and should not consume all slots.
        for target in reversed(msgs[:-2]):
            if used >= max_marks:
                break
            mark_message(target)

        # Optional pre-warm for the next request, but only after reusable history
        # got priority.
        if used < max_marks:
            mark_message(msgs[-1])

    @staticmethod
    def _convert_usage_anthropic(usage: Any) -> dict[str, Any]:
        if not isinstance(usage, dict):
            return {}
        # Anthropic input_tokens НЕ включает cache_read/cache_creation —
        # это отдельные счётчики. Чтобы посчитать полную стоимость без
        # кэш-скидок, складываем всё в input_tokens.
        cache_read = int(usage.get("cache_read_input_tokens") or 0)
        cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
        inp = int(usage.get("input_tokens") or 0) + cache_read + cache_creation
        outp = int(usage.get("output_tokens") or 0)
        if cache_read or cache_creation:
            logger.debug(
                "anthropic prompt-cache | read={} created={} fresh_input={} (hit_ratio={:.0%})",
                cache_read,
                cache_creation,
                usage.get("input_tokens") or 0,
                cache_read / inp if inp else 0.0,
            )
        return {
            "input_tokens": inp,
            "output_tokens": outp,
            "total_tokens": inp + outp,
            # Разбивка для наблюдаемости кэша (не влияет на учёт стоимости —
            # input_tokens по-прежнему включает оба кэш-счётчика).
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_creation,
        }

    async def ainvoke(self, messages: list[BaseMessage], **kwargs) -> AIMessage:
        self.refresh_credentials()
        params = self._build_params_anthropic(**kwargs)
        system_prompt, msgs = self._convert_messages_anthropic(messages)
        if self._system_as_first_message:
            system_prompt, msgs = self._apply_system_as_message(system_prompt, msgs)
        if system_prompt:
            params["system"] = system_prompt
        params["messages"] = msgs

        if tools := kwargs.get("tools"):
            choice = kwargs.get("tool_choice", "auto")
            if choice != "none":
                params["tools"] = self._convert_tools_to_anthropic(_tools_for_model(tools=tools, model=self.model))
                tc = self._map_tool_choice(choice)
                if tc is not None:
                    params["tool_choice"] = tc

        self._inject_extra_metadata(params)
        self._inject_billing_header(params)
        self._apply_cache_control(params)

        logger.debug(f"[CACHE DEBUG] Sending to {self._base_url}")
        logger.debug(f"[CACHE DEBUG] system blocks: {len(params.get('system', []))}")
        logger.debug(f"[CACHE DEBUG] messages count: {len(params.get('messages', []))}")
        for i, msg in enumerate(params.get("messages", [])):
            content = msg.get("content", msg)
            if isinstance(content, list):
                logger.debug(
                    f"[CACHE DEBUG]   msg[{i}] role={msg.get('role')} blocks={len(content)}"
                )
            else:
                logger.debug(
                    f"[CACHE DEBUG]   msg[{i}] role={msg.get('role')} text_len={len(str(content))}"
                )

        data = await self._http_post_raw(params)
        return self._parse_anthropic_response(data)

    async def astream(self, messages: list[BaseMessage], **kwargs) -> AsyncIterator[AIMessageChunk]:
        """Stream native messages and close the response if the consumer stops early"""
        self.refresh_credentials()
        params = self._build_params_anthropic(**kwargs)
        system_prompt, msgs = self._convert_messages_anthropic(messages)
        if self._system_as_first_message:
            system_prompt, msgs = self._apply_system_as_message(system_prompt, msgs)
        if system_prompt:
            params["system"] = system_prompt
        params["messages"] = msgs
        params["stream"] = True
        if tools := kwargs.get("tools"):
            choice = kwargs.get("tool_choice", "auto")
            if choice != "none":
                params["tools"] = self._convert_tools_to_anthropic(_tools_for_model(tools=tools, model=self.model))
                tc = self._map_tool_choice(choice)
                if tc is not None:
                    params["tool_choice"] = tc

        self._inject_extra_metadata(params)
        self._inject_billing_header(params)
        self._apply_cache_control(params)

        logger.debug(f"[CACHE DEBUG STREAM] Sending to {self._base_url}")
        logger.debug(f"[CACHE DEBUG STREAM] system blocks: {len(params.get('system', []))}")
        logger.debug(f"[CACHE DEBUG STREAM] messages count: {len(params.get('messages', []))}")
        for i, msg in enumerate(params.get("messages", [])):
            content = msg.get("content", msg)
            if isinstance(content, list):
                logger.debug(
                    f"[CACHE DEBUG STREAM]   msg[{i}] role={msg.get('role')} blocks={len(content)}"
                )
            else:
                logger.debug(
                    f"[CACHE DEBUG STREAM]   msg[{i}] role={msg.get('role')} text_len={len(str(content))}"
                )

        async with aclosing(thing=self._astream_anthropic(params=params)) as stream:
            async for chunk in stream:
                yield chunk

    async def _astream_anthropic(self, params: dict[str, Any]) -> AsyncIterator[AIMessageChunk]:
        """Stream events using the native provider's configured HTTP transport"""
        dynamic_timeout = self._calc_timeout(params)

        # state: index → {"name": str, "id": str, "args": str}
        current_blocks: dict[int, dict] = {}
        usage_acc: dict = {}

        if self._use_aiohttp and _AIOHTTP_AVAILABLE:
            async with aclosing(thing=self._aiohttp_sse_parse(
                params=params, current_blocks=current_blocks, usage_acc=usage_acc,
            )) as stream:
                async for chunk in stream:
                    yield chunk

            return

        raw_events: list[dict[str, Any]] | None = None

        if api_raw_enabled():
            raw_events = []

        await self._throttle_rpm()

        async with (
            self._httpx_client(dynamic_timeout=dynamic_timeout, api_format="anthropic") as (client, timeout),
            client.stream(
                method="POST",
                url=self._build_request_url(),
                json=params,
                headers=self._get_headers(),
                timeout=timeout,
            ) as resp,
        ):
            if resp.status_code in self._RETRYABLE_STATUS_CODES:
                error_text = (await resp.aread()).decode("utf-8", errors="ignore")
                raise _RetryableStreamError(
                    resp.status_code,
                    f"{self._provider_name} API Error {resp.status_code}: {error_text}",
                )
            if resp.status_code != 200:
                error_text = (await resp.aread()).decode("utf-8", errors="ignore")
                raise ValueError(
                    f"{self._provider_name} API Error {resp.status_code}: {error_text}"
                )

            line_buffer = ""
            decoder = codecs.getincrementaldecoder("utf-8")()
            finish_reason = "stop"
            body = resp.aiter_bytes()

            async for raw_bytes in body:
                line_buffer += decoder.decode(raw_bytes)
                while "\n" in line_buffer:
                    line, line_buffer = line_buffer.split("\n", 1)
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if not data_str:
                        continue
                    try:
                        event = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue

                    if raw_events is not None:
                        raw_events.append(event)

                    etype = event.get("type")
                    if etype == "error":
                        log_api_raw({"type": "error", "error": event.get("error")})
                        # Anthropic шлёт `event: error` отдельным SSE-событием
                        # (overloaded_error, api_error и т.п.). Раньше оно
                        # молча игнорировалось → стрим «зависал» пустым.
                        err = event.get("error") or {}
                        err_type = err.get("type") or "error"
                        err_msg = err.get("message") or str(event)
                        raise ValueError(
                            f"{self._provider_name} stream error [{err_type}]: {err_msg}"
                        )
                    if etype == "message_start":
                        usage = (event.get("message") or {}).get("usage") or {}
                        if usage:
                            usage_acc.update(usage)
                        continue

                    if etype == "content_block_start":
                        idx = event.get("index", 0)
                        block = event.get("content_block") or {}
                        btype = block.get("type")
                        if btype == "tool_use":
                            current_blocks[idx] = {
                                "name": block.get("name") or "",
                                "id": block.get("id") or "",
                                "args": "",
                            }
                            yield AIMessageChunk(
                                content="",
                                tool_call_chunks=[
                                    {
                                        "index": idx,
                                        "id": current_blocks[idx]["id"],
                                        "name": current_blocks[idx]["name"],
                                        "args": "",
                                    }
                                ],
                            )
                        elif btype not in ("text",):
                            # thinking/redacted_thinking и прочие будущие типы
                            # блоков обрабатываются в content_block_delta, но
                            # незнакомый тип здесь означает, что мы можем
                            # потерять его дельты — сигналим в лог.
                            logger.warning(
                                f"{self._provider_name} unknown content_block type "
                                f"{btype!r} at index {idx} — block content may be dropped"
                            )
                        continue

                    if etype == "content_block_delta":
                        idx = event.get("index", 0)
                        delta = event.get("delta") or {}
                        dtype = delta.get("type")
                        if dtype == "text_delta":
                            text = delta.get("text", "") or ""
                            if text:
                                yield AIMessageChunk(content=text)
                        elif dtype == "input_json_delta":
                            args_piece = delta.get("partial_json", "") or ""
                            if idx in current_blocks:
                                current_blocks[idx]["args"] += args_piece
                            if args_piece:
                                yield AIMessageChunk(
                                    content="",
                                    tool_call_chunks=[
                                        {
                                            "index": idx,
                                            "id": current_blocks.get(idx, {}).get("id"),
                                            "name": current_blocks.get(idx, {}).get("name"),
                                            "args": args_piece,
                                        }
                                    ],
                                )
                        elif dtype == "thinking_delta":
                            # Some Anthropic extended thinking — кладём в reasoning_content
                            thinking = delta.get("thinking", "") or ""
                            if thinking:
                                yield AIMessageChunk(
                                    content="",
                                    additional_kwargs={"reasoning_content": thinking},
                                )
                        continue

                    if etype == "content_block_stop":
                        idx = event.get("index", 0)

                        if idx in current_blocks:
                            yield AIMessageChunk(content="", tool_call_chunks=[{"index": idx, "confirmed": True}])

                        continue

                    if etype == "message_delta":
                        stop_reason = (event.get("delta") or {}).get("stop_reason")
                        if stop_reason:
                            finish_reason = str(stop_reason)
                        usage = event.get("usage") or {}
                        if usage:
                            # output_tokens обновляется в message_delta
                            for k, v in usage.items():
                                usage_acc[k] = v
                        continue

                    if etype == "message_stop":
                        if raw_events is not None:
                            log_api_raw(response=finalize_anthropic_stream(events=raw_events))

                        yield AIMessageChunk(
                            content="",
                            usage_metadata=self._convert_usage_anthropic(usage_acc),
                            response_metadata={
                                "finish_reason": finish_reason,
                                "stream_complete": True,
                            },
                        )
                        await _finish_http_body(body=body, headers=resp.headers)
                        return

            if raw_events is not None:
                log_api_raw(response=finalize_anthropic_stream(events=raw_events))

            yield AIMessageChunk(
                content="",
                response_metadata={
                    "finish_reason": None,
                    "stream_complete": False,
                    "stream_incomplete": True,
                },
            )

    @asynccontextmanager
    async def _aiohttp_session(self, *, proxy: str | None):
        """Lease a proxy-specific session without retaining cookies between requests"""
        scope = current_model_request_scope()

        if scope is None:
            async with aiohttp.ClientSession() as session:
                yield session

            return

        yield scope.acquire(
            key=("aiohttp", "anthropic", proxy),
            create=lambda: aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()),
            close=aiohttp.ClientSession.close,
        )

    async def _aiohttp_sse_parse(
        self,
        params: dict[str, Any],
        current_blocks: dict,
        usage_acc: dict,
    ) -> AsyncIterator[AIMessageChunk]:
        """SSE стрим через aiohttp — парсит события идентично _astream_anthropic."""
        if aiohttp is None:
            raise RuntimeError("aiohttp transport is unavailable: install the aiohttp extra")

        url = self._build_request_url()
        headers = self._get_headers()
        raw_events: list[dict[str, Any]] | None = None

        if api_raw_enabled():
            raw_events = []

        read_timeout = self._calc_timeout(params=params)
        connect_timeout = network_timeout(seconds=30)
        scope = current_model_request_scope()

        if scope is not None and scope.min_network_timeout:
            timeout = aiohttp.ClientTimeout(sock_read=read_timeout, connect=connect_timeout)
        else:
            timeout = aiohttp.ClientTimeout(total=read_timeout, connect=connect_timeout)

        proxy = self._get_proxy() or None

        async with self._aiohttp_session(proxy=proxy) as session:
            async with session.post(url=url, json=params, headers=headers, proxy=proxy, timeout=timeout) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    if resp.status in self._RETRYABLE_STATUS_CODES:
                        raise _RetryableStreamError(
                            resp.status,
                            f"{self._provider_name} HTTP {resp.status}: {text[:400]}",
                        )
                    raise ValueError(f"{self._provider_name} HTTP {resp.status}: {text[:400]}")
                line_buffer = ""
                decoder = codecs.getincrementaldecoder("utf-8")()
                finish_reason = "stop"
                body = aiter(resp.content)

                async for raw_bytes in body:
                    line_buffer += decoder.decode(raw_bytes)
                    while "\n" in line_buffer:
                        line, line_buffer = line_buffer.split("\n", 1)
                        line = line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[len("data:") :].strip()
                        if not data_str:
                            continue
                        try:
                            event = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if raw_events is not None:
                            raw_events.append(event)

                        etype = event.get("type")
                        if etype == "error":
                            log_api_raw({"type": "error", "error": event.get("error")})
                            err = event.get("error") or {}
                            err_type = err.get("type") or "error"
                            err_msg = err.get("message") or str(event)
                            raise ValueError(
                                f"{self._provider_name} stream error [{err_type}]: {err_msg}"
                            )
                        if etype == "content_block_delta":
                            idx = event.get("index", 0)
                            delta = event.get("delta") or {}
                            dtype = delta.get("type")
                            if dtype == "text_delta":
                                text_val = delta.get("text") or ""
                                if text_val:
                                    yield AIMessageChunk(content=text_val)
                            elif dtype == "input_json_delta":
                                if idx in current_blocks:
                                    args_chunk = delta.get("partial_json") or ""
                                    current_blocks[idx]["args"] += args_chunk
                                    yield AIMessageChunk(
                                        content="",
                                        tool_call_chunks=[
                                            {
                                                "index": idx,
                                                "id": None,
                                                "name": None,
                                                "args": args_chunk,
                                            }
                                        ],
                                    )
                            elif dtype == "thinking_delta":
                                thinking = delta.get("thinking") or ""

                                if thinking:
                                    yield AIMessageChunk(
                                        content="",
                                        additional_kwargs={"reasoning_content": thinking},
                                    )

                        elif etype == "message_start":
                            usage = (event.get("message") or {}).get("usage") or {}
                            if usage:
                                usage_acc.update(usage)
                        elif etype == "content_block_start":
                            idx = event.get("index", 0)
                            block = event.get("content_block") or {}
                            if block.get("type") == "tool_use":
                                current_blocks[idx] = {
                                    "name": block.get("name") or "",
                                    "id": block.get("id") or "",
                                    "args": "",
                                }
                                yield AIMessageChunk(
                                    content="",
                                    tool_call_chunks=[
                                        {
                                            "index": idx,
                                            "id": current_blocks[idx]["id"],
                                            "name": current_blocks[idx]["name"],
                                            "args": "",
                                        }
                                    ],
                                )
                        elif etype == "content_block_stop":
                            idx = event.get("index", 0)

                            if idx in current_blocks:
                                yield AIMessageChunk(content="", tool_call_chunks=[{"index": idx, "confirmed": True}])

                        elif etype == "message_delta":
                            stop_reason = (event.get("delta") or {}).get("stop_reason")
                            if stop_reason:
                                finish_reason = str(stop_reason)
                            usage = event.get("usage") or {}
                            for k, v in usage.items():
                                usage_acc[k] = v
                        elif etype == "message_stop":
                            if raw_events is not None:
                                log_api_raw(response=finalize_anthropic_stream(events=raw_events))

                            yield AIMessageChunk(
                                content="",
                                usage_metadata=self._convert_usage_anthropic(usage_acc),
                                response_metadata={
                                    "finish_reason": finish_reason,
                                    "stream_complete": True,
                                },
                            )
                            await _finish_http_body(body=body, headers=resp.headers, transport_errors=(aiohttp.ClientError,))
                            return

                if raw_events is not None:
                    log_api_raw(response=finalize_anthropic_stream(events=raw_events))

                yield AIMessageChunk(
                    content="",
                    response_metadata={
                        "finish_reason": None,
                        "stream_complete": False,
                        "stream_incomplete": True,
                    },
                )

    async def _http_post_raw(self, params: dict[str, Any]) -> dict[str, Any]:
        """Read a buffered native Messages response using the configured HTTP transport"""
        if self._use_aiohttp and _AIOHTTP_AVAILABLE:
            return await self._aiohttp_post_raw(params=params)

        name = self._provider_name
        url = self._build_request_url()
        dynamic_timeout = self._calc_timeout(params)
        await self._throttle_rpm()
        headers = self._get_headers()

        async with self._httpx_client(dynamic_timeout=dynamic_timeout, api_format="anthropic") as (client, timeout):
            resp = await client.post(url=url, json=params, headers=headers, timeout=timeout)

        if resp.status_code in (*self._RETRYABLE_STATUS_CODES, *self._CREDENTIAL_ROTATE_STATUS_CODES):
            raise _RetryableStreamError(status_code=resp.status_code, message=f"{name} API Error {resp.status_code}: {resp.text}")

        if resp.status_code != 200:
            raise ValueError(f"{name} API Error {resp.status_code}: {resp.text}")

        data = resp.json()
        log_api_raw(data)
        return data

    async def _aiohttp_post_raw(self, params: dict[str, Any]) -> dict[str, Any]:
        """Альтернативный POST через aiohttp (обход httpx TLS fingerprint блокировки)."""
        if aiohttp is None:
            raise RuntimeError("aiohttp transport is unavailable: install the aiohttp extra")

        url = self._build_request_url()
        timeout = aiohttp.ClientTimeout(total=self._calc_timeout(params=params), connect=network_timeout(seconds=30))
        await self._throttle_rpm()
        headers = self._get_headers()
        proxy = self._get_proxy() or None

        async with self._aiohttp_session(proxy=proxy) as session:
            async with session.post(url=url, json=params, headers=headers, proxy=proxy, timeout=timeout) as resp:
                text = await resp.text()

                if resp.status in (*self._RETRYABLE_STATUS_CODES, *self._CREDENTIAL_ROTATE_STATUS_CODES):
                    raise _RetryableStreamError(status_code=resp.status, message=f"{self._provider_name} HTTP {resp.status}: {text[:200]}")

                if resp.status != 200:
                    raise ValueError(f"{self._provider_name} HTTP {resp.status}: {text[:400]}")

                data = json.loads(s=text)
                log_api_raw(data)
                return data

    def _parse_anthropic_response(self, data: dict[str, Any]) -> AIMessage:
        """Preserve visible text, exposed thinking and native tool calls"""
        content_blocks = data.get("content") or []
        # Некоторые прокси при ошибке авторизации/маршрутизации отвечают
        # HTTP 200 с пустым content. Не превращаем это в "пустой ответ".
        if not content_blocks and data.get("stop_reason") != "end_turn":
            raise ValueError(
                f"{self._provider_name} empty Anthropic response: "
                f"stop_reason={data.get('stop_reason')!r}, model={data.get('model')!r}"
            )
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[dict] = []
        for block in content_blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text_parts.append(block.get("text") or "")
            elif btype == "thinking":
                thinking_parts.append(block["thinking"])
            elif btype == "tool_use":
                tool_calls.append(
                    {
                        "id": block.get("id") or "",
                        "name": block.get("name") or "",
                        "args": block.get("input") or {},
                        "type": "tool_call",
                    }
                )

        usage_metadata = self._convert_usage_anthropic(data.get("usage") or {})
        return AIMessage(
            content="".join(text_parts),
            additional_kwargs={"reasoning_content": "".join(thinking_parts)},
            tool_calls=tool_calls,
            usage_metadata=usage_metadata,
            response_metadata={
                "model_name": data.get("model", self.model),
                "finish_reason": data.get("stop_reason", "stop") or "stop",
            },
        )


def create_anthropic_provider(
    definition: ApiProviderDefinition,
    model_id: str,
    *, configuration: ApiConfiguration,
    **kwargs: Any,
) -> AnthropicProvider:
    api_key = configuration.get_api_key(provider_id=definition.id)
    auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()
    env_base_url = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
    if definition.id == "anthropic" and auth_token:
        # Совместимость с Claude Code/Anthropic SDK env: ANTHROPIC_AUTH_TOKEN
        # используется как Bearer-токен, а ANTHROPIC_BASE_URL переопределяет host.
        api_key = auth_token
    if not api_key and definition.requires_auth:
        raise ValueError(
            f"API key not set for provider '{definition.id}'. Use /api → provider → Set key."
        )

    model_info = definition.get_model_info(model_id)
    actual_model = model_info.id if model_info else model_id

    provider = AnthropicProvider(
        configuration=configuration,
        model=actual_model,
        temperature=kwargs.get("temperature"),
        reasoning_effort=kwargs.get("reasoning_effort"),
        max_tokens=kwargs.get("max_tokens", 4096),
        timeout=definition.timeout or 300,
    )
    provider._provider_name = definition.name
    provider._provider_id = definition.id
    provider._proxy = definition.proxy
    provider._api_credentials = configuration.get_api_credentials(provider_id=definition.id)
    if definition.id == "anthropic" and auth_token:
        provider._api_credentials = [
            {
                "key": auth_token,
                "proxy": "",
                "main": True,
                "name": "ANTHROPIC_AUTH_TOKEN",
            }
        ]
        provider._use_bearer_auth = True
    base_url = (
        env_base_url if definition.id == "anthropic" and env_base_url else definition.base_url
    )
    provider._base_url = (base_url or "https://api.anthropic.com").rstrip("/")
    provider._extra_headers = dict(definition.default_headers or {})
    extra = definition.extra or {}
    prompt_cache_enabled = extra.get("prompt_cache", True)
    if isinstance(prompt_cache_enabled, str):
        # Значения, записанные прежним tri-state контрактом (auto/on/off).
        prompt_cache_enabled = {"on": True, "auto": True, "off": False}.get(
            prompt_cache_enabled.lower(), True
        )
    if not isinstance(prompt_cache_enabled, bool):
        raise ValueError(
            f"Provider {definition.id} has invalid prompt_cache value: {prompt_cache_enabled!r}"
        )
    provider._prompt_cache_enabled = prompt_cache_enabled
    provider._append_query = extra.get("append_query", "")
    provider._session_id_header = extra.get("session_id_header", "")
    provider._billing_header = extra.get("billing_header", "")
    provider._inject_metadata = extra.get("inject_metadata", {})
    provider._use_aiohttp = bool(extra.get("use_aiohttp", False))
    provider._system_as_first_message = bool(extra.get("system_as_first_message", False))
    provider._use_bearer_auth = bool(extra.get("use_bearer_auth", provider._use_bearer_auth))
    provider.streaming = bool(getattr(definition, "streaming", True))

    logger.debug(f"Created Anthropic provider: {definition.name} / {actual_model}")
    return provider


__all__ = ["AnthropicProvider", "create_anthropic_provider"]
