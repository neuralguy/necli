from __future__ import annotations

import asyncio
import codecs
import json
import threading
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx

from necli.application.model_request_scope import current_model_request_scope, network_timeout
from necli.core.json_parser import loads_lenient
from necli.core.models.provider_messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    ToolMessage,
)
from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.infrastructure.configuration.logger import api_raw_enabled, log_api_raw, logger
from necli.infrastructure.providers._retry import PermanentAPIError, StreamIncompleteError
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_catalog import get_pricing
from necli.infrastructure.providers.stream_response import finalize_openai_chat_stream
from necli.infrastructure.providers.tool_schemas import _tools_for_model

_SUPPORTED_PROXY_SCHEMES: tuple[str, ...] = ("http://", "https://", "socks5://", "socks5h://")


async def _finish_http_body(
    *,
    body: AsyncIterator[bytes],
    headers: Mapping[str, str],
    transport_errors: tuple[type[Exception], ...] = (httpx.TransportError, httpx.DecodingError),
) -> None:
    """Consume framed HTTP bodies after the final SSE event when pooling can reuse the socket"""
    if current_model_request_scope() is None or headers.get("connection", "").lower() == "close":
        return

    if "content-length" not in headers and "transfer-encoding" not in headers:
        return

    async def drain() -> None:
        """Read through the end of the HTTP body without parsing more events"""
        async for _ in body:
            pass

    try:
        await asyncio.wait_for(fut=drain(), timeout=1.0)
    except (asyncio.TimeoutError, *transport_errors) as error:
        logger.debug(f"Completed SSE stream could not release a reusable connection: {error!r}")


def _normalize_proxy_value(proxy: str) -> str:
    """Normalize a configured proxy URL to a scheme httpx understands"""

    value = (proxy or "").strip()

    if not value:
        return ""

    lowered = value.lower()

    if lowered.startswith("socks://"):
        return "socks5h://" + value[len("socks://") :]

    for scheme in _SUPPORTED_PROXY_SCHEMES:
        if lowered.startswith(scheme):
            return value

    raise ValueError(
        f"Invalid proxy URL {value!r}: supported schemes are "
        f"{', '.join(_SUPPORTED_PROXY_SCHEMES)} (set via /proxy)"
    )


class _RetryableStreamError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(message)


def _format_api_error(
    provider_name: str, status_code: int, body: str, content_type: str = ""
) -> str:
    text = body.strip()
    low_text = text.lower()
    low_prefix = low_text[:500]
    low_content_type = (content_type or "").lower()
    is_html = "text/html" in low_content_type or low_prefix.startswith(("<!doctype html", "<html"))
    is_cloudflare = "cloudflare" in low_text or "cf-error" in low_text

    if is_html:
        if is_cloudflare:
            detail = "Cloudflare returned an HTML error page"
            ray_marker = "Cloudflare Ray ID:"
            if ray_marker in text:
                ray_tail = text.split(ray_marker, 1)[1]
                ray_id = ray_tail.split("</", 1)[0].strip()
                ray_id = " ".join(
                    ray_id.replace('<strong class="font-semibold">', "")
                    .replace("</strong>", "")
                    .split()
                )
                if ray_id:
                    detail += f" (Ray ID: {ray_id})"
            if 500 <= status_code <= 599:
                detail += "; the upstream host is failing, try again later"
        else:
            detail = "server returned HTML instead of JSON/SSE; check base_url/path"
        return f"{provider_name} API Error {status_code}: {detail}"

    if len(text) > 1000:
        text = text[:1000].rstrip() + "..."
    return f"{provider_name} API Error {status_code}: {text}"


class BaseProvider:
    """Базовый класс для HTTP LLM-провайдеров (OpenAI-совместимый формат)."""

    _RETRYABLE_STATUS_CODES: tuple[int, ...] = (429, 500, 502, 503, 504, 520, 524, 529)
    _CREDENTIAL_ROTATE_STATUS_CODES: tuple[int, ...] = (402, 429)

    def __init__(
        self,
        model: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int = 120,
        streaming: bool = True,
        reasoning_effort: str | None = None,
        pro: bool = False,
        fast: bool = False,
        thinking: bool | None = None,
        configuration: ApiConfiguration | None = None,
    ) -> None:
        self.configuration = configuration
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.streaming = streaming
        self.reasoning_effort = reasoning_effort
        self.pro = pro
        self.fast = fast
        self.thinking = thinking

        # Переопределяются наследниками / фабриками
        self._api_url: str = ""
        self._provider_name: str = "Provider"
        self._provider_id: str = ""
        self._proxy: str = ""
        self._api_credentials: list[dict[str, Any]] = []
        # Эфемерный ключ из headless run --key подменяет конфиг в памяти
        # и не должен затираться перезагрузкой из файла
        self._credentials_pinned: bool = False
        # Один provider instance намеренно разделяется между главным агентом и
        # субагентами ради стабильного session-id/prompt-cache. Индекс credential
        # при этом обязан быть локальным для конкретного async task: иначе
        # параллельная ротация ключа в одном запросе меняет key/proxy другого.
        self._credential_index_ctx: ContextVar[int] = ContextVar(
            f"provider_credential_index_{id(self)}",
            default=0,
        )
        self._prompt_cache_enabled: bool = False
        # Метки времени запросов по индексу ключа для per-key RPM-лимита.
        # Lock нужен только на короткое резервирование временного слота; во
        # время asyncio.sleep он не удерживается.
        self._request_timestamps: dict[int, list[float]] = {}
        self._rpm_lock = threading.Lock()
        self._cache_creation_factor: float = 1.25
        self._cache_read_factor: float = 0.1

    def _calc_timeout(self, params: dict[str, Any], base: int = 20) -> float:
        """Calculate the transport timeout from request size and the owner's floor"""
        pending = list(params.get("messages", []))
        total_chars = 0

        while pending and base + total_chars // 1000 < 300:
            value = pending.pop()

            if isinstance(value, str):
                total_chars += len(value)
            elif isinstance(value, dict):
                pending.extend(value.keys())
                pending.extend(value.values())
            elif isinstance(value, (list, tuple)):
                pending.extend(value)
            else:
                total_chars += len(str(object=value))

        return network_timeout(seconds=min(max(base + total_chars // 1000, self.timeout), 300))

    @property
    def _credential_index(self) -> int:
        return self._credential_index_ctx.get()

    @_credential_index.setter
    def _credential_index(self, value: int) -> None:
        self._credential_index_ctx.set(int(value))

    def refresh_credentials(self) -> None:
        """Reload credentials from config so edited keys apply without restart"""

        if not self._provider_id or self.configuration is None:
            return

        if self._credentials_pinned:
            return

        self._api_credentials = self.configuration.get_api_credentials(provider_id=self._provider_id)

    def _get_api_key(self) -> str:
        if not self._api_credentials:
            return ""
        return self._api_credentials[self._credential_index % len(self._api_credentials)].get(
            "key", ""
        )

    def _get_proxy(self) -> str:
        if self._api_credentials:
            proxy = self._api_credentials[self._credential_index % len(self._api_credentials)].get(
                "proxy", ""
            )
            if proxy:
                return proxy
        return self._proxy

    def _http_client_kwargs(self, dynamic_timeout: float) -> dict[str, Any]:
        """Build shared httpx.AsyncClient kwargs for one API request"""

        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(timeout=dynamic_timeout, connect=network_timeout(seconds=30.0)),
            "limits": httpx.Limits(
                max_connections=5, max_keepalive_connections=2, keepalive_expiry=5.0
            ),
            "trust_env": False,
        }
        proxy = _normalize_proxy_value(self._get_proxy())

        if proxy:
            kwargs["proxy"] = proxy

        return kwargs

    @asynccontextmanager
    async def _httpx_client(self, *, dynamic_timeout: float, api_format: str = "openai_compatible"):
        """Lease a client by effective proxy without retaining request cookies or timeout"""
        options = self._http_client_kwargs(dynamic_timeout=dynamic_timeout)
        timeout = options.pop("timeout", httpx.USE_CLIENT_DEFAULT)
        scope = current_model_request_scope()

        if scope is None:
            async with httpx.AsyncClient(**options) as client:
                yield client, timeout

            return

        client = scope.acquire(
            key=("httpx", api_format, options.get("proxy"), options.get("transport")),
            create=lambda: httpx.AsyncClient(
                cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())), **options,
            ),
            close=httpx.AsyncClient.aclose,
        )
        yield client, timeout

    def _main_credential_index(self) -> int:
        for index, credential in enumerate(self._api_credentials):
            if credential.get("main"):
                return index
        return 0

    def _reset_api_credential_index(self) -> None:
        if self._api_credentials:
            self._credential_index = self._main_credential_index()

    def _rotate_api_credential(self, reason: str) -> None:
        if len(self._api_credentials) <= 1:
            return
        old_index = self._credential_index % len(self._api_credentials)
        self._credential_index = (old_index + 1) % len(self._api_credentials)
        logger.warning(
            f"{self._provider_name} rotating API key | reason={reason} | "
            f"key={self._credential_index + 1}/{len(self._api_credentials)}"
        )

    async def _throttle_rpm(self) -> None:
        """Ждёт, если текущий ключ превысил свой per-key RPM-лимит.

        Лимит опционален: rpm <= 0 или отсутствует — без троттлинга.
        """
        if not self._api_credentials:
            return
        index = self._credential_index % len(self._api_credentials)
        cred = self._api_credentials[index]
        try:
            rpm = float(cred.get("rpm") or 0)
        except (TypeError, ValueError):
            rpm = 0.0
        if rpm <= 0:
            return
        interval = 60.0 / rpm
        now = time.monotonic()
        with self._rpm_lock:
            stamps = self._request_timestamps.setdefault(index, [])
            stamps[:] = [t for t in stamps if now - t < 60.0]
            # Резервируем следующий слот под lock. Два одновременных task теперь
            # не могут оба увидеть один и тот же last timestamp и стартовать
            # одновременно после одинакового sleep.
            scheduled_at = max(now, (stamps[-1] + interval) if stamps else now)
            stamps.append(scheduled_at)
        delay = scheduled_at - now
        if delay > 0:
            logger.info(
                f"{self._provider_name} rpm limit {rpm:g}/min | "
                f"key={index + 1}/{len(self._api_credentials)} | wait {delay:.1f}s"
            )
            await asyncio.sleep(delay)

    @property
    def cache_cost_factors(self) -> tuple[float, float]:
        """Return creation and read multipliers used for prompt-cache billing"""
        return self._cache_creation_factor, self._cache_read_factor

    def _usage_cost(self, usage: dict) -> float:
        """Стоимость запроса в долларах по usage и ценам модели (за 1M токенов).

        Запись в кэш и чтение из него тарифицируются отдельно через
        _cache_creation_factor и _cache_read_factor. Входные токены уже включают
        обе кэш-части.
        """
        inp = float(usage.get("input_tokens") or usage.get("input") or 0)
        out = float(usage.get("output_tokens") or usage.get("output") or 0)
        cache_read = float(usage.get("cache_read_input_tokens") or usage.get("cache_read") or 0)
        cache_creation = float(
            usage.get("cache_creation_input_tokens") or usage.get("cache_creation") or 0
        )

        cached_input = cache_creation + cache_read
        if cached_input > inp:
            raise ValueError(f"Cache tokens ({cached_input}) exceed input tokens ({inp})")

        providers = ()

        if self.configuration is not None:
            providers = tuple(self.configuration.list_api_configs())

        in_price, out_price = get_pricing(model=self.model, providers=providers)
        regular_input = inp - cached_input
        input_cost = (
            regular_input
            + cache_creation * self._cache_creation_factor
            + cache_read * self._cache_read_factor
        ) * in_price
        return (input_cost + out * out_price) / 1_000_000.0

    def spend_usage(self, usage: dict) -> None:
        """Списывает стоимость запроса с баланса текущего ключа.

        Баланс хранится в .data/apis.json (по умолчанию 0), цена берётся из
        конфигурации модели. Нет цены/ключа в конфиге — списание пропускается.
        """
        if not self._api_credentials:
            return

        cost = self._usage_cost(usage)
        cred = self._api_credentials[self._credential_index % len(self._api_credentials)]
        if self.configuration is None:
            return

        new_balance = self.configuration.spend_api_credential(provider_id=self._provider_id, key=cred["key"], amount=cost)

        if new_balance is not None:
            cred["balance"] = new_balance
            logger.info(
                f"{self._provider_name} balance −{cost:.6f}$ → {new_balance:.4f}$ "
                f"(key {self._credential_index + 1}/{len(self._api_credentials)})"
            )

    def _build_request_url(self) -> str:
        """Return the request endpoint. Providers may override URL construction."""
        return self._api_url

    def _get_headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._get_api_key()}",
            "Content-Type": "application/json",
        }
        return headers

    def _build_params(self, **kwargs: Any) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
        }
        temperature = kwargs.get("temperature", self.temperature)
        if temperature is not None:
            params["temperature"] = temperature

        max_tokens = kwargs.get("max_tokens", self.max_tokens)
        if max_tokens is not None:
            params["max_tokens"] = max_tokens

        effort = kwargs.get("reasoning_effort", self.reasoning_effort)

        if effort == "default":
            effort = None

        if kwargs.get("pro", self.pro):
            params["reasoning"] = {"mode": "pro"}

            if effort:
                params["reasoning"]["effort"] = effort

        elif effort:
            params["reasoning_effort"] = effort

        if kwargs.get("fast", self.fast):
            params["service_tier"] = "priority"

        thinking = kwargs.get("thinking", self.thinking)
        if thinking is not None:
            params["chat_template_kwargs"] = {"enable_thinking": thinking}

        response_format = kwargs.get("response_format")
        if response_format is not None:
            params["response_format"] = response_format

        return params

    @property
    def selected_model(self) -> str:
        """Return the model serving the current request"""
        return self.model

    @property
    def model_capabilities(self) -> ModelCapabilities:
        """Return the effective capabilities for this model"""
        prompt_cache = PromptCacheCapability.NONE

        if self._uses_anthropic_cache_control():
            prompt_cache = PromptCacheCapability.EXPLICIT

        return ModelCapabilities(prompt_cache=prompt_cache)

    def _uses_anthropic_cache_control(self) -> bool:
        """Return whether requests include Anthropic cache_control fields"""
        return self._prompt_cache_enabled

    @staticmethod
    def _as_text_blocks(content: Any) -> list[dict[str, Any]]:
        if isinstance(content, list):
            blocks: list[dict[str, Any]] = []
            for part in content:
                if isinstance(part, str):
                    if part:
                        blocks.append({"type": "text", "text": part})
                elif isinstance(part, dict):
                    if part.get("type") == "text":
                        blocks.append({"type": "text", "text": part.get("text", "")})
                    else:
                        blocks.append(dict(part))
            return blocks
        return [{"type": "text", "text": "" if content is None else str(content)}]

    def _apply_openai_compatible_cache_control(self, params: dict[str, Any]) -> None:
        """Add Anthropic cache breakpoints when explicitly enabled.

        Placement mirrors AnthropicProvider. The stable system and history prefix
        comes first. The volatile latest user and tool turn comes last.
        """
        if not self._uses_anthropic_cache_control():
            return

        msgs = params.get("messages")
        if not isinstance(msgs, list) or not msgs:
            return

        marked = 0

        for message in msgs:
            if not isinstance(message, dict) or message.get("role") != "system":
                continue

            blocks = self._as_text_blocks(message.get("content"))

            if blocks:
                blocks[-1]["cache_control"] = {"type": "ephemeral"}
                message["content"] = blocks
                marked += 1
                break

        for message in reversed(msgs[:-2]):
            if marked >= 4:
                break

            if not isinstance(message, dict) or message.get("role") == "system":
                continue

            blocks = self._as_text_blocks(message.get("content"))

            if not blocks:
                continue

            blocks[-1]["cache_control"] = {"type": "ephemeral"}
            message["content"] = blocks
            marked += 1

        if marked < 4:
            message = msgs[-1]

            if isinstance(message, dict) and message.get("role") != "system":
                blocks = self._as_text_blocks(message.get("content"))

                if blocks:
                    blocks[-1]["cache_control"] = {"type": "ephemeral"}
                    message["content"] = blocks

    async def ainvoke(self, messages: list[BaseMessage], **kwargs) -> AIMessage:
        self.refresh_credentials()
        params = self._build_params(**kwargs)
        params["messages"] = self._convert_messages(messages)
        if tools := kwargs.get("tools"):
            params["tools"] = _tools_for_model(tools=tools, model=self.model)
            params["tool_choice"] = kwargs.get("tool_choice", "auto")
        self._apply_openai_compatible_cache_control(params)
        return await self._http_post(params)

    async def astream(
        self,
        messages: list[BaseMessage],
        **kwargs,
    ) -> AsyncIterator[AIMessageChunk]:
        """Stream response chunks and close the owned transport on interruption"""
        self.refresh_credentials()
        params = self._build_params(**kwargs)
        params["messages"] = self._convert_messages(messages)
        params["stream"] = True
        # Некоторые провайдеры не шлют usage в стриме без этого флага
        params["stream_options"] = {"include_usage": True}
        if stop := kwargs.get("stop"):
            params["stop"] = stop

        if tools := kwargs.get("tools"):
            params["tools"] = _tools_for_model(tools=tools, model=self.model)
            params["tool_choice"] = kwargs.get("tool_choice", "auto")

        self._apply_openai_compatible_cache_control(params)

        async with aclosing(thing=self._astream_attempt(params=params)) as stream:
            async for chunk in stream:
                yield chunk

    async def _astream_attempt(self, params: dict[str, Any]) -> AsyncIterator[AIMessageChunk]:
        await self._throttle_rpm()
        dynamic_timeout = self._calc_timeout(params)
        line_buffer = ""
        decoder = codecs.getincrementaldecoder("utf-8")()
        saw_terminal = False
        saw_model_event = False
        sse_event_type = ""
        raw_events: list[dict[str, Any]] | None = None

        if api_raw_enabled():
            raw_events = []

        async with (
            self._httpx_client(dynamic_timeout=dynamic_timeout) as (client, timeout),
            client.stream(
                method="POST",
                url=self._build_request_url(),
                json=params,
                headers=self._get_headers(),
                timeout=timeout,
            ) as resp,
        ):
            if (
                resp.status_code in self._RETRYABLE_STATUS_CODES
                or resp.status_code in self._CREDENTIAL_ROTATE_STATUS_CODES
            ):
                error_text = (await resp.aread()).decode("utf-8", errors="ignore")
                raise _RetryableStreamError(
                    resp.status_code,
                    _format_api_error(
                        self._provider_name,
                        resp.status_code,
                        error_text,
                        resp.headers.get("content-type") or "",
                    ),
                )
            if resp.status_code != 200:
                error_text = (await resp.aread()).decode("utf-8", errors="ignore")

                raise PermanentAPIError(
                    _format_api_error(
                        self._provider_name,
                        resp.status_code,
                        error_text,
                        resp.headers.get("content-type") or "",
                    )
                )

            content_type = (resp.headers.get("content-type") or "").lower()
            if "text/html" in content_type:
                error_text = (await resp.aread()).decode("utf-8", errors="ignore")
                raise PermanentAPIError(
                    _format_api_error(
                        self._provider_name,
                        resp.status_code,
                        error_text,
                        content_type,
                    )
                )

            body = resp.aiter_bytes()

            async for raw_bytes in body:
                line_buffer += decoder.decode(raw_bytes)

                while "\n" in line_buffer:
                    line, line_buffer = line_buffer.split("\n", 1)
                    line = line.strip()
                    if not line:
                        sse_event_type = ""
                        continue
                    if line.startswith("event:"):
                        sse_event_type = line[len("event:") :].strip().lower()
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if data_str == "[DONE]":
                        if not saw_model_event:
                            raise StreamIncompleteError(
                                f"{self._provider_name} returned no model response before [DONE]"
                            )
                        saw_terminal = True

                        if raw_events is not None:
                            log_api_raw(response=finalize_openai_chat_stream(events=raw_events))

                        # Явно отмечаем корректное завершение даже у прокси,
                        # которые не прислали finish_reason в предыдущем чанке.
                        yield AIMessageChunk(
                            content="",
                            response_metadata={"stream_complete": True},
                        )

                        await _finish_http_body(body=body, headers=resp.headers)

                        return

                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    if raw_events is not None:
                        raw_events.append(chunk)

                    if ("error" in chunk and isinstance(chunk["error"], dict | str)) or sse_event_type == "error":
                        # Some compatible gateways send `event: error` with a
                        # bare {message, status} object rather than an `error`
                        # wrapper. Without honoring the event name, this would
                        # be misclassified as a missing model event and retried.
                        err = chunk.get("error", chunk)
                        log_api_raw({"error": err})
                        if isinstance(err, dict):
                            msg = err.get("message", str(err))
                            code = err.get("code") or err.get("status") or err.get("status_code")
                        else:
                            msg = str(err)
                            code = None
                        try:
                            code = int(code) if code is not None else None
                        except (TypeError, ValueError):
                            code = None
                        if code in (
                            *self._RETRYABLE_STATUS_CODES,
                            *self._CREDENTIAL_ROTATE_STATUS_CODES,
                        ):
                            raise _RetryableStreamError(
                                code,
                                f"{self._provider_name} stream error: {msg}",
                            )

                        if code is None and "upstream stream failed" in str(msg).casefold():
                            raise StreamIncompleteError(
                                f"{self._provider_name} stream error: {msg}"
                            )

                        raise PermanentAPIError(
                            f"{self._provider_name} stream error: {msg}"
                        )

                    choices = chunk.get("choices") or []
                    if not choices:
                        # некоторые провайдеры шлют usage отдельным чанком
                        usage = chunk.get("usage")
                        if usage:
                            yield AIMessageChunk(
                                content="",
                                usage_metadata=self._convert_usage(usage),
                            )
                        continue

                    saw_model_event = True
                    finish_reason = choices[0].get("finish_reason")
                    if finish_reason is not None:
                        saw_terminal = True

                    delta = choices[0].get("delta") or {}
                    content = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    tool_call_chunks = self._parse_streaming_tool_calls(delta.get("tool_calls"))

                    usage = chunk.get("usage")
                    usage_metadata = self._convert_usage(usage) if usage else {}

                    # ВАЖНО: reasoning отдаём ТОЛЬКО как per-delta кусок в
                    # additional_kwargs. При слиянии чанков (final_chunk + chunk)
                    # строковые additional_kwargs объединяются в полный текст
                    # рассуждения. Дублировать его ещё и кумулятивно в
                    # response_metadata нельзя: при слиянии чанков кумулятивные
                    # значения складывались бы повторно (double-count).
                    yield AIMessageChunk(
                        content=content,
                        tool_call_chunks=tool_call_chunks,
                        additional_kwargs=({"reasoning_content": reasoning} if reasoning else {}),
                        response_metadata={
                            "finish_reason": finish_reason,
                            "stream_complete": bool(finish_reason is not None),
                        },
                        usage_metadata=usage_metadata,
                    )

            # HTTP body can end cleanly at the transport layer even when the
            # upstream SSE generation was cut off. Without [DONE] or any
            # non-null finish_reason this is an incomplete model response, not
            # a successful stop. Surface it as metadata instead of silently
            # treating EOF as completion.
            if not saw_terminal:
                if raw_events is not None:
                    log_api_raw(response=finalize_openai_chat_stream(events=raw_events))

                # A successful HTTP status is not proof of a model response.
                # Some gateways return HTTP 200 with an empty SSE body after
                # an upstream failure. Do not turn that into a successful,
                # empty agent reply; let the bounded outer retry recover.
                if not saw_model_event:
                    raise StreamIncompleteError(
                        f"{self._provider_name} returned HTTP 200 with no model SSE events"
                    )
                logger.warning(
                    "{} stream ended without [DONE] or finish_reason",
                    self._provider_name,
                )
                # Чистое закрытие тела без терминального события: контент уже
                # доставлен, транспортной ошибки не было. Отличаем от обрыва
                # по таймауту/протоколу — такой ответ принимаем как есть
                # (см. stream_eof_clean в _retry), иначе провайдеры без
                # [DONE] заставляли бы перегенерировать весь запрос.
                yield AIMessageChunk(
                    content="",
                    response_metadata={
                        "finish_reason": None,
                        "stream_complete": False,
                        "stream_incomplete": True,
                        "stream_eof_clean": True,
                    },
                )
            else:
                # Some OpenAI-compatible servers omit [DONE] but do send a
                # terminal finish_reason. Log the reconstructed final response.
                if raw_events is not None:
                    log_api_raw(response=finalize_openai_chat_stream(events=raw_events))

    @staticmethod
    def _convert_usage(usage: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(usage, dict):
            return {}
        input_details = usage.get("prompt_tokens_details") or {}
        cached_tokens = 0
        if isinstance(input_details, dict):
            cached_tokens = int(input_details.get("cached_tokens") or 0)
        result = {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "input_token_details": input_details,
            "output_token_details": usage.get("completion_tokens_details") or {},
        }
        if cached_tokens:
            result["cache_read_input_tokens"] = cached_tokens
        return result

    def _convert_messages(self, messages: list[BaseMessage]) -> list[dict[str, Any]]:
        result = []
        for msg in messages:
            role = msg.role or "user"
            content = msg.content

            if content is None:
                content = ""
            elif isinstance(content, list):
                has_image = any(
                    isinstance(p, dict) and p.get("type") == "image_url" for p in content
                )
                if has_image:
                    normalized: list[Any] = []
                    for part in content:
                        if isinstance(part, str):
                            if part:
                                normalized.append({"type": "text", "text": part})
                        elif isinstance(part, dict):
                            normalized.append(part)
                    content = normalized
                else:
                    parts = []
                    for part in content:
                        if isinstance(part, str):
                            parts.append(part)
                        elif isinstance(part, dict) and "text" in part:
                            parts.append(part["text"])
                    content = "".join(parts)

            if isinstance(content, list):
                item: dict[str, Any] = {"role": role, "content": content}
            else:
                item = {"role": role, "content": str(content)}

            if isinstance(msg, AIMessage):
                reasoning = ""
                add_kw = getattr(msg, "additional_kwargs", None) or {}
                if isinstance(add_kw, dict):
                    reasoning = add_kw.get("reasoning_content") or ""
                if not reasoning:
                    resp_meta = getattr(msg, "response_metadata", None) or {}
                    if isinstance(resp_meta, dict):
                        reasoning = resp_meta.get("reasoning_content") or ""
                if reasoning:
                    item["reasoning_content"] = reasoning

                if msg.tool_calls:
                    item["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["args"]),
                            },
                        }
                        for tc in msg.tool_calls
                    ]

            if isinstance(msg, ToolMessage):
                item["tool_call_id"] = msg.tool_call_id

            result.append(item)
        return result

    def _parse_streaming_tool_calls(self, raw: Any) -> list[dict[str, Any]]:
        if not raw:
            return []
        result: list[dict[str, Any]] = []
        for tc in raw:
            if not isinstance(tc, dict):
                continue
            func = tc.get("function") or {}
            result.append(
                {
                    "name": func.get("name") or None,
                    "args": func.get("arguments") or "",
                    "id": tc.get("id") or None,
                    "index": tc.get("index", 0),
                }
            )
        return result

    def _parse_tool_calls(self, raw_tool_calls: Any) -> list[dict]:
        result = []
        for tc in raw_tool_calls or []:
            if isinstance(tc, dict):
                tc_id = tc.get("id", "")
                func = tc.get("function", {})
                func_name = func.get("name", "")
                func_args_str = func.get("arguments", "{}")
            else:
                continue
            try:
                if isinstance(func_args_str, str):
                    if func_args_str.strip():
                        args = loads_lenient(func_args_str)
                    else:
                        args = {}
                else:
                    args = func_args_str

                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError as parse_error:
                if isinstance(func_args_str, str):
                    raw_args = func_args_str
                else:
                    raw_args = str(func_args_str)

                args = {
                    "_invalid_json": True,
                    "_raw_args": raw_args,
                    "_parse_error": str(parse_error),
                }
            result.append({"name": func_name, "args": args, "id": tc_id, "type": "tool_call"})
        return result

    def _parse_response(self, data: dict[str, Any]) -> AIMessage:
        try:
            if "choices" not in data or not data["choices"]:
                raise ValueError("No choices in response")

            choice = data["choices"][0]
            message = choice.get("message", {})
            content = message.get("content", "") or ""

            raw_tool_calls = message.get("tool_calls")
            tool_calls = self._parse_tool_calls(raw_tool_calls) if raw_tool_calls else []

            reasoning = message.get("reasoning_content", "") or message.get("reasoning", "") or ""
            finish_reason = choice.get("finish_reason", "stop") or "stop"

            usage = data.get("usage", {})
            usage_metadata = self._convert_usage(usage)
            response_metadata = {
                "model_name": data.get("model", self.model),
                "finish_reason": finish_reason,
                "reasoning_content": reasoning,
            }

            return AIMessage(
                content=content,
                tool_calls=tool_calls,
                usage_metadata=usage_metadata,
                response_metadata=response_metadata,
                additional_kwargs=(
                    {"reasoning_content": response_metadata["reasoning_content"]}
                    if response_metadata["reasoning_content"]
                    else {}
                ),
            )
        except (KeyError, TypeError, ValueError) as e:
            logger.error(
                f"Parse error {self._provider_name} | {type(e).__name__}: {e} | raw={str(data)[:500]}"
            )
            raise ValueError(
                f"{self._provider_name}: failed to parse response: {type(e).__name__}: {e}"
            ) from e

    async def _http_post(self, params: dict[str, Any]) -> AIMessage:
        """Send one non-streaming request with typed HTTP failure classification"""
        name = self._provider_name
        url = self._build_request_url()
        dynamic_timeout = self._calc_timeout(params)

        await self._throttle_rpm()
        headers = self._get_headers()

        async with self._httpx_client(dynamic_timeout=dynamic_timeout) as (client, timeout):
            resp = await client.post(url=url, json=params, headers=headers, timeout=timeout)

        if resp.status_code != 200:
            error_text = _format_api_error(
                provider_name=name,
                status_code=resp.status_code,
                body=resp.text,
                content_type=resp.headers.get("content-type") or "",
            )

            if resp.status_code in (*self._CREDENTIAL_ROTATE_STATUS_CODES, *self._RETRYABLE_STATUS_CODES):
                raise _RetryableStreamError(status_code=resp.status_code, message=error_text)

            raise PermanentAPIError(error_text)

        content_type = (resp.headers.get("content-type") or "").lower()
        if "text/html" in content_type:
            raise PermanentAPIError(
                _format_api_error(
                    name,
                    resp.status_code,
                    resp.text,
                    content_type,
                )
            )

        data = resp.json()
        log_api_raw(data)
        return self._parse_response(data)


__all__ = ["BaseProvider"]
