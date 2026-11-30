import asyncio
import inspect
import json
import math
import re
import time
from collections.abc import Awaitable
from io import StringIO
from typing import cast

import httpx

from necli.core.json_parser import fix_invalid_json_escapes, loads_lenient
from necli.core.models.provider_messages import AIMessageChunk, _tc_chunks_to_tool_calls
from necli.core.models.streaming import ModelRetryAttempted, ModelRetryScheduled
from necli.infrastructure.configuration.logger import _redact_sensitive_text, error, logger, warning
from necli.infrastructure.persistence.settings_store import get

_RETRY_DELAYS = (2.0, 3.0, 5.0, 10.0, 15.0, 15.0)
_MAX_RETRIES = len(_RETRY_DELAYS) + 1
_IDLE_ATTEMPT_LIMIT = 3
_MAX_DELAY = _RETRY_DELAYS[-1]
# Пол на паузу между ретраями. Прокси (onlysq) присылает Retry-After: 0 →
# раньше это давало 8 ретраев за ~2мс (видно в логах "retry in 0.0s attempt 7/8"):
# попытки сгорали впустую, сервер не успевал остыть → запрос всё равно падал.
# Любую посчитанную паузу поднимаем минимум до этого значения.
_MIN_RETRY_DELAY = 2.0


def _stream_idle_timeout() -> float:
    """Read the configured stream idle timeout in seconds"""
    value = get(key="stream_idle_timeout", default=180)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 180.0
    timeout = float(value)
    if not math.isfinite(timeout) or timeout < 1 or timeout > 3600:
        return 180.0
    return timeout


class PermanentAPIError(ValueError):
    """Non-retryable provider response, such as invalid parameters or credentials."""


class RouterRoutesUnavailable(RuntimeError):
    """All routes in a sequential router failed within one circuit"""


class ProxyResponseError(ConnectionError):
    """A proxy returned its failure as model response text"""


class StreamIdleTimeout(TimeoutError):
    """Провайдер не прислал ни одного stream-чанка за idle-интервал."""


class StreamIncompleteError(ConnectionError):
    """Транспорт завершил stream без терминального события провайдера."""


# Matches a numeric delay in Retry-After error text with common separators
_RETRY_AFTER_RE = re.compile(r"retry[- ]?after[\"'\s:=]+(\d+(?:\.\d+)?)", re.IGNORECASE)


def _retry_after_seconds(exc: Exception) -> float | None:
    headers = getattr(exc, "response_headers", None) or getattr(exc, "headers", None)
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == "retry-after":
                try:
                    return float(v)
                except (TypeError, ValueError):
                    break
    m = _RETRY_AFTER_RE.search(str(exc))
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _backoff_delay(attempt: int, exc: Exception) -> float:
    hint = _retry_after_seconds(exc)
    if hint is not None:
        # Уважаем Retry-After, но не ниже пола: hint=0 от прокси не должен
        # превращаться в мгновенный ретрай-впустую.
        return min(max(hint, _MIN_RETRY_DELAY), _MAX_DELAY)
    idx = min(attempt, len(_RETRY_DELAYS) - 1)
    return max(_RETRY_DELAYS[idx], _MIN_RETRY_DELAY)


def _raise_proxy_error(*, text: str) -> None:
    """Propagate proxy failures delivered as successful model response text"""
    normalized_text = text.strip().lower()
    aborted = "request aborted" in normalized_text
    http_error = "http error" in normalized_text and any(code in normalized_text for code in ("502", "503", "524"))

    if "ask_proxy" in normalized_text and (aborted or http_error):
        raise ProxyResponseError(text)


def _retry_reason(exception: Exception) -> str:
    """Keep the transport's cause when the outer exception has no useful message"""
    causes: list[str] = []
    current: BaseException | None = exception

    while current is not None and len(causes) < 6:
        message = _redact_sensitive_text(text=str(current))
        name = type(current).__name__
        causes.append(f"{name}: {message}" if message else name)
        if current.__cause__ is not None:
            current = current.__cause__
        elif isinstance(current, (httpx.TransportError, OSError)) and not current.__suppress_context__:
            current = current.__context__
        else:
            break

    return " <- ".join(causes)


async def with_throttle_retry(coro_factory, on_retry=None, on_retry_attempt=None, *, event_sink=None, retry_on_error: bool = True):
    """Retry failed model requests and publish every scheduled retry"""
    for attempt in range(_MAX_RETRIES):
        try:
            result = await coro_factory()

            if hasattr(result, "content") and isinstance(result.content, str):
                _raise_proxy_error(text=result.content)

            return result
        except Exception as e:
            if not retry_on_error or isinstance(e, (PermanentAPIError, RouterRoutesUnavailable)):
                raise

            if attempt >= _MAX_RETRIES - 1:
                error("api.request.error", exception=_retry_reason(exception=e), attempts=attempt + 1)
                raise

            delay = _backoff_delay(attempt, e)
            warning("api.request.retry", attempt=attempt + 1, total=len(_RETRY_DELAYS), reason=_retry_reason(exception=e), delay=delay)

            retry_event = ModelRetryScheduled(attempt=attempt + 1, total=len(_RETRY_DELAYS), error=e, delay=delay)
            sink = event_sink

            if sink is not None:
                sink.emit(event=retry_event)

            if on_retry_attempt:
                on_retry_attempt(attempt + 1, len(_RETRY_DELAYS), e)

            if on_retry:
                on_retry()

            await asyncio.sleep(delay)

            if sink is not None:
                sink.emit(event=ModelRetryAttempted(attempt=attempt + 1, total=len(_RETRY_DELAYS), error=e))

    raise RuntimeError("with_throttle_retry: retries exhausted without result")


class _StreamTextBuffer:
    """Accumulate deltas and accept cumulative provider snapshots"""

    def __init__(self) -> None:
        """Initialize an append-only text buffer"""
        self.buffer = StringIO()

    def append(self, *, piece: str) -> None:
        """Append a delta or only the new suffix of a cumulative snapshot"""
        length = self.buffer.tell()

        if length and len(piece) >= length:
            if piece.startswith(self.buffer.getvalue()):
                piece = piece[length:]

        self.buffer.write(piece)

    def snapshot(self) -> str:
        """Materialize the current response for delivery or completion"""
        return self.buffer.getvalue()

    def __len__(self) -> int:
        """Return the accumulated character count without materializing text"""
        return self.buffer.tell()


async def stream_with_throttle_retry(
    astream_factory,
    on_chunk,
    on_retry=None,
    on_retry_attempt=None,
    on_tool_chunk=None,
    on_reasoning_chunk=None,
    *,
    event_sink=None,
    idle_timeout: float | None = None,
    retry_on_error: bool = True,
    throttle_text: bool = True,
):
    """Streams text content with throttle retry.

    on_chunk(full_text) receives rate-limited cumulative snapshots and a final flush
    on_tool_chunk(chunks) — called with raw tool_call_chunks for native tools API.
    on_reasoning_chunk(full_reasoning) receives rate-limited reasoning snapshots
    Returns final AIMessageChunk (accumulated) so caller can extract tool_calls.

    Важно: native tool args НЕ сворачиваются через ``final_chunk + chunk`` на
    каждом SSE-чанке. Старый путь каждый раз копировал всю уже накопленную JSON
    строку и заново пытался json.loads() полного partial args внутри
    AIMessageChunk.__add__, что давало квадратичную стоимость на больших
    patch_file/create_file вызовах. Здесь храним args как список delta-fragments
    и материализуем JSON ровно один раз в конце стрима.
    """
    def _accumulate_tool_chunks(
        acc: dict[int, dict],
        order: list[int],
        chunks: list | None,
    ) -> None:
        for ch in chunks or []:
            if not isinstance(ch, dict):
                continue
            idx = ch.get("index", 0)
            if not isinstance(idx, int):
                idx = 0
            if idx not in acc:
                acc[idx] = {
                    "id": None,
                    "name": None,
                    "parts": [],
                    "last_piece": "",
                    "cumulative": False,
                }
                order.append(idx)
            slot = acc[idx]
            if ch.get("id") and not slot["id"]:
                slot["id"] = ch["id"]
            if ch.get("name") and not slot["name"]:
                slot["name"] = ch["name"]

            args_piece = ch.get("args")
            if isinstance(args_piece, dict):

                args_piece = json.dumps(args_piece, ensure_ascii=False)
            if not isinstance(args_piece, str) or not args_piece:
                continue

            last_piece = slot["last_piece"]
            # Некоторые OpenAI-compatible прокси присылают не delta, а весь
            # накопленный args. Детектируем это по ростущему prefix и не
            # складываем O(N²) повторяющиеся копии.
            if (
                last_piece
                and last_piece.lstrip().startswith("{")
                and len(args_piece) >= len(last_piece)
                and args_piece.startswith(last_piece)
            ):
                slot["parts"] = [args_piece]
                slot["cumulative"] = True
            elif slot["cumulative"] and slot["parts"]:
                # После cumulative-последовательности провайдер теоретически
                # может продолжить обычными delta: сохраняем уже полный prefix
                # первым fragment и дописываем suffix.
                slot["parts"].append(args_piece)
            else:
                slot["parts"].append(args_piece)
            slot["last_piece"] = args_piece

    def _finalize_tool_chunks(acc: dict[int, dict], order: list[int]) -> list[dict]:
        out: list[dict] = []
        for idx in order:
            slot = acc[idx]
            out.append(
                {
                    "index": idx,
                    "id": slot["id"],
                    "name": slot["name"],
                    "args": "".join(slot["parts"]),
                }
            )
        return out

    def _result_chunk(
        *,
        full_text: str,
        full_reasoning: str,
        tool_acc: dict[int, dict],
        tool_order: list[int],
        latest_direct_tool_calls: list,
        latest_usage: dict,
        merged_additional_kwargs: dict,
        merged_response_metadata: dict,
        saw_chunk: bool,
    ):

        final_tc_chunks = _finalize_tool_chunks(tool_acc, tool_order)
        if merged_response_metadata.get("stream_incomplete"):
            completed_chunks = []
            for tool_chunk in final_tc_chunks:
                try:
                    raw_args = tool_chunk.get("args") or ""
                    parsed_args = loads_lenient(raw_args)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue

                if isinstance(parsed_args, dict):
                    fixed_args = fix_invalid_json_escapes(raw_args)

                    if fixed_args != raw_args:
                        tool_chunk = dict(tool_chunk)
                        tool_chunk["args"] = fixed_args

                    completed_chunks.append(tool_chunk)
            final_tc_chunks = completed_chunks
        final_tool_calls = _tc_chunks_to_tool_calls(final_tc_chunks)
        if not final_tool_calls and latest_direct_tool_calls:
            final_tool_calls = latest_direct_tool_calls
        if full_reasoning:
            merged_additional_kwargs["reasoning_content"] = full_reasoning
        if not saw_chunk:
            return AIMessageChunk(content=full_text)
        return AIMessageChunk(
            content=full_text,
            tool_calls=final_tool_calls,
            tool_call_chunks=final_tc_chunks,
            usage_metadata=latest_usage,
            additional_kwargs=merged_additional_kwargs,
            response_metadata=merged_response_metadata,
        )

    async def _notify_retry(exc: Exception, current_attempt: int, *, retry_limit: int = _MAX_RETRIES) -> None:
        """Publish the next streaming attempt and its actual retry budget"""
        delay = _backoff_delay(current_attempt, exc)
        total = retry_limit - 1
        warning(
            "api.request.retry",
            attempt=current_attempt + 1,
            total=total,
            reason=_retry_reason(exception=exc),
            delay=delay,
        )
        sink = event_sink

        if sink is not None:
            sink.emit(event=ModelRetryScheduled(attempt=current_attempt + 1, total=total, error=exc, delay=delay))

        if on_retry_attempt:
            on_retry_attempt(current_attempt + 1, total, exc)

        if on_retry:
            on_retry()

        await asyncio.sleep(delay)

        if sink is not None:
            sink.emit(event=ModelRetryAttempted(attempt=current_attempt + 1, total=total, error=exc))

    def _publish_confirmed_tools(*, indexes: list[int]) -> None:
        """Release completed calls once while retaining their provider indexes"""
        if on_tool_chunk is None:
            return

        accepted = []

        for index in indexes:
            if index in confirmed_indexes:
                continue

            tool = tool_acc[index]
            arguments = "".join(tool["parts"])

            try:
                parsed = loads_lenient(text=arguments)
            except (TypeError, ValueError):
                continue

            if not tool["name"] or not isinstance(parsed, dict):
                continue

            confirmed_indexes.add(index)
            accepted.append({"index": index, "id": tool["id"], "name": tool["name"], "args": arguments, "confirmed": True})

        if accepted:
            on_tool_chunk(accepted)

    def _confirmed_partial(*, exception: Exception) -> AIMessageChunk:
        """Preserve released calls and expose an interrupted response without replay"""
        warning("api.stream.interrupted_after_tools", reason=_retry_reason(exception=exception))
        merged_response_metadata["stream_incomplete"] = True
        merged_response_metadata["stream_error"] = str(exception)
        return _result_chunk(
            full_text=text_buffer.snapshot(), full_reasoning=reasoning_buffer.snapshot(),
            tool_acc=tool_acc, tool_order=[index for index in tool_order if index in confirmed_indexes],
            latest_direct_tool_calls=[], latest_usage=latest_usage,
            merged_additional_kwargs=merged_additional_kwargs,
            merged_response_metadata=merged_response_metadata, saw_chunk=saw_chunk,
        )

    # Между ретраями on_chunk получает ПОЛНЫЙ текст с нуля. Чтобы при повторе
    # после частичного стрима не «откатить» UI назад и не продублировать вывод,
    # эмитим on_chunk только когда накопленный текст длиннее уже отданного.
    emitted_text_len = 0

    async def publish_text(*, force: bool = False) -> None:
        """Deliver cumulative snapshots at a bounded rate and flush pending text"""
        nonlocal emitted_text_len, last_text_update
        now = time.monotonic()

        if len(text_buffer) <= emitted_text_len:
            return

        if throttle_text and not force and emitted_text_len and now - last_text_update < 0.05:
            return

        emitted_text_len = len(text_buffer)
        last_text_update = now
        callback_result = on_chunk(text_buffer.snapshot())

        if inspect.isawaitable(object=callback_result):
            await cast(Awaitable, callback_result)

    if idle_timeout is None:
        idle_timeout = _stream_idle_timeout()

    attempt = 0
    best_partial = None
    while attempt < _MAX_RETRIES:
        text_buffer = _StreamTextBuffer()
        reasoning_buffer = _StreamTextBuffer()
        last_text_update = 0.0
        last_reasoning_update = 0.0
        emitted_reasoning_len = 0
        tool_acc: dict[int, dict] = {}
        tool_order: list[int] = []
        merged_response_metadata: dict = {}
        merged_additional_kwargs: dict = {}
        latest_usage: dict = {}
        latest_direct_tool_calls: list = []
        saw_chunk = False
        stream = astream_factory()
        iterator = stream.__aiter__()
        stream_idle = False
        terminal_deadline = None
        preview_started = False
        confirmed_indexes: set[int] = set()

        try:
            while True:
                chunk_timeout = idle_timeout

                if terminal_deadline is not None:
                    chunk_timeout = min(chunk_timeout, max(0.0, terminal_deadline - asyncio.get_running_loop().time()))

                try:
                    chunk = await asyncio.wait_for(fut=iterator.__anext__(), timeout=chunk_timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    stream_idle = terminal_deadline is None
                    break

                saw_chunk = True
                tc_chunks = getattr(chunk, "tool_call_chunks", None)
                if tc_chunks:
                    await publish_text(force=True)

                    if on_reasoning_chunk and len(reasoning_buffer) > emitted_reasoning_len:
                        on_reasoning_chunk(reasoning_buffer.snapshot())
                        emitted_reasoning_len = len(reasoning_buffer)

                    _accumulate_tool_chunks(acc=tool_acc, order=tool_order, chunks=list(tc_chunks))

                    if on_tool_chunk is not None:
                        previews = [dict(tool, confirmed=False) for tool in tc_chunks]
                        previews[0]["reset"] = not preview_started
                        on_tool_chunk(previews)
                        preview_started = True

                    completed_indexes = []

                    for tool in tc_chunks:
                        index = tool.get("index", 0)
                        completed_indexes.extend(previous for previous in tool_order if previous < index)

                        if tool.get("confirmed"):
                            completed_indexes.append(index)

                    _publish_confirmed_tools(indexes=completed_indexes)
                direct_tool_calls = getattr(chunk, "tool_calls", None) or []
                if direct_tool_calls:
                    latest_direct_tool_calls = list(direct_tool_calls)

                add_kw = getattr(chunk, "additional_kwargs", None) or {}
                if isinstance(add_kw, dict):
                    for k, v in add_kw.items():
                        if k != "reasoning_content":
                            merged_additional_kwargs[k] = v
                    r_piece = add_kw.get("reasoning_content") or ""
                    if r_piece:
                        reasoning_buffer.append(piece=r_piece)
                        now = time.monotonic()

                        if on_reasoning_chunk and (not emitted_reasoning_len or now - last_reasoning_update >= 0.05):
                            on_reasoning_chunk(reasoning_buffer.snapshot())
                            emitted_reasoning_len = len(reasoning_buffer)
                            last_reasoning_update = now

                response_meta = getattr(chunk, "response_metadata", None) or {}
                if isinstance(response_meta, dict):
                    merged_response_metadata.update(response_meta)

                    if terminal_deadline is None and (response_meta.get("stream_complete") or response_meta.get("finish_reason") is not None):
                        terminal_deadline = asyncio.get_running_loop().time() + 1.0

                usage = getattr(chunk, "usage_metadata", None) or {}
                if usage:
                    latest_usage = usage

                content = chunk.content if hasattr(chunk, "content") else str(chunk)
                if isinstance(content, list):
                    parts = []
                    for part in content:
                        if isinstance(part, str):
                            parts.append(part)
                        elif isinstance(part, dict):
                            text = part.get("text")
                            if isinstance(text, str):
                                parts.append(text)
                    content = "".join(parts)
                elif not isinstance(content, str):
                    content = str(content)
                if content:
                    text_buffer.append(piece=content)
                    await publish_text()

            await publish_text(force=True)

            if on_reasoning_chunk and len(reasoning_buffer) > emitted_reasoning_len:
                on_reasoning_chunk(reasoning_buffer.snapshot())
                emitted_reasoning_len = len(reasoning_buffer)

            if stream_idle:
                if not saw_chunk:
                    raise StreamIdleTimeout(
                        f"API stream stalled: no chunks for {idle_timeout:.0f}s"
                    )
                merged_response_metadata["stream_incomplete"] = True
                logger.warning(
                    "API stream idle for {:.1f}s after partial response",
                    idle_timeout,
                )
            result = _result_chunk(
                full_text=text_buffer.snapshot(),
                full_reasoning=reasoning_buffer.snapshot(),
                tool_acc=tool_acc,
                tool_order=tool_order,
                latest_direct_tool_calls=latest_direct_tool_calls,
                latest_usage=latest_usage,
                merged_additional_kwargs=merged_additional_kwargs,
                merged_response_metadata=merged_response_metadata,
                saw_chunk=saw_chunk,
            )
            _raise_proxy_error(text=result.content)

            if not merged_response_metadata.get("stream_incomplete"):
                if not tool_order and latest_direct_tool_calls:
                    direct_chunks = []

                    for index, call in enumerate(latest_direct_tool_calls):
                        direct_chunks.append({"index": index, "id": call.get("id"), "name": call.get("name"), "args": call.get("args")})

                    _accumulate_tool_chunks(acc=tool_acc, order=tool_order, chunks=direct_chunks)

                _publish_confirmed_tools(indexes=tool_order)
                return result

            if confirmed_indexes:
                return _confirmed_partial(exception=StreamIncompleteError("API stream ended after completed tool calls"))

            if not retry_on_error:
                raise StreamIncompleteError("API stream ended without a terminal event")

            if result.tool_calls or result.tool_call_chunks:
                logger.warning("Discarding unconfirmed streamed tool calls")
                if attempt >= _MAX_RETRIES - 1:
                    raise StreamIncompleteError(
                        "API stream ended without confirming tool calls"
                    )
                await _notify_retry(
                    StreamIncompleteError("API stream ended before tool confirmation"), attempt
                )
                attempt += 1
                continue

            if best_partial is None or len(text_buffer) > len(best_partial.content or ""):
                best_partial = result
            if attempt >= _MAX_RETRIES - 1:
                if best_partial is not None and not (
                    best_partial.tool_calls or best_partial.tool_call_chunks
                ):
                    return best_partial
                raise StreamIncompleteError("API stream retries exhausted before tool confirmation")

            incomplete = StreamIncompleteError("API stream ended without a terminal event")
            await _notify_retry(incomplete, attempt)
            attempt += 1
            continue
        except asyncio.CancelledError:
            await publish_text(force=True)

            if on_reasoning_chunk and len(reasoning_buffer) > emitted_reasoning_len:
                on_reasoning_chunk(reasoning_buffer.snapshot())

            raise
        except Exception as e:
            await publish_text(force=True)

            if on_reasoning_chunk and len(reasoning_buffer) > emitted_reasoning_len:
                on_reasoning_chunk(reasoning_buffer.snapshot())

            if confirmed_indexes:
                return _confirmed_partial(exception=e)

            if not retry_on_error or isinstance(e, (PermanentAPIError, RouterRoutesUnavailable)):
                raise

            if saw_chunk and not isinstance(e, ProxyResponseError):
                merged_response_metadata["stream_incomplete"] = True
                partial = _result_chunk(
                    full_text=text_buffer.snapshot(),
                    full_reasoning=reasoning_buffer.snapshot(),
                    tool_acc=tool_acc,
                    tool_order=tool_order,
                    latest_direct_tool_calls=latest_direct_tool_calls,
                    latest_usage=latest_usage,
                    merged_additional_kwargs=merged_additional_kwargs,
                    merged_response_metadata=merged_response_metadata,
                    saw_chunk=True,
                )
                if best_partial is None or len(partial.content or "") > len(
                    best_partial.content or ""
                ):
                    best_partial = partial
            retry_limit = _MAX_RETRIES

            if isinstance(e, StreamIdleTimeout):
                retry_limit = _IDLE_ATTEMPT_LIMIT

            if attempt < retry_limit - 1:
                await _notify_retry(e, attempt, retry_limit=retry_limit)
                attempt += 1
                continue

            if best_partial is not None and not (
                best_partial.tool_calls or best_partial.tool_call_chunks
            ):
                warning("api.stream.retries_exhausted_partial", reason=_retry_reason(exception=e), attempts=attempt + 1)
                return best_partial
            error("api.request.error", exception=_retry_reason(exception=e), attempts=attempt + 1)
            raise
        finally:
            aclose = getattr(iterator, "aclose", None)

            if callable(aclose):
                await aclose()
