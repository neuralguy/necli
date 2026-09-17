"""Адаптер для интеграции API-провайдеров с агентным циклом necli.

Прямые httpx-вызовы API провайдеров без браузерных интеграций,
сохраняя совместимость с существующим agent loop.

В API-режиме используются НАТИВНЫЕ tool calls через function calling:
  - инструменты передаются через параметр tools при bind_tools
  - модель возвращает AIMessage с tool_calls
  - результаты возвращаются как ToolMessage в истории

"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import inspect
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from apis._retry import stream_with_throttle_retry, with_throttle_retry
from apis.base import BaseProvider
from apis.helper_models import configured_route, effective_action_route, effective_route, image_mode
from apis.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from apis.registry import get_provider, invalidate_provider_instances
from config.autoprune import feature_applies_to_llm, feature_profile, profile_get
from config.logger import logger
from prompts.helpers import (
    IMAGE_DESCRIPTION_PROMPT,
    build_poke_prompt,
    build_recap_prompt,
)
from tools.runtime.models import BackgroundTaskNotification
from tools.runtime.result_cache import current_result_cache


def _provider_kwargs() -> dict:
    """User-configurable generation params from config.json.

    Keys are optional: omitted means provider's own default.
    """
    import config as _cfg

    kw: dict = {}
    temp = _cfg.get("temperature")
    if isinstance(temp, int | float) and not isinstance(temp, bool):
        kw["temperature"] = float(temp)
    mt = _cfg.get("max_tokens", 0)
    if isinstance(mt, int | float) and int(mt) > 0:
        kw["max_tokens"] = int(mt)
    effort = _cfg.get("reasoning_effort", "")
    if isinstance(effort, str) and effort:
        kw["reasoning_effort"] = effort
    thinking = _cfg.get("thinking", False)
    if thinking:
        kw["thinking"] = True
    return kw


_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


def _cleanup_docx_shot(path: Path) -> None:
    try:
        from config.paths import BASE_DIR

        shots_dir = (BASE_DIR / "docx_shots").resolve()
        resolved = path.resolve()
        if shots_dir == resolved.parent:
            resolved.unlink(missing_ok=True)
            logger.info("API docx shot cleaned: {}", resolved.name)
    except Exception:
        logger.debug("API docx shot cleanup failed: {}", path, exc_info=True)


def _build_multimodal_content(text: str, image_paths: list) -> list[dict]:
    """Строит multimodal content для HumanMessage: текст + base64 изображения."""
    parts: list[dict] = []
    if text:
        parts.append({"type": "text", "text": text})
    for p in image_paths:
        path = Path(p)
        try:
            if not path.exists():
                logger.warning(f"API image skip (not found): {path}")
                continue
            mime = _IMAGE_MIME.get(path.suffix.lower(), "image/png")
            data = path.read_bytes()
            b64 = base64.b64encode(data).decode("ascii")
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )
            logger.info(f"API image attached: {path.name} ({len(data)} bytes, {mime})")
            _cleanup_docx_shot(path)
        except Exception as e:
            logger.warning(f"API image read failed for {p}: {type(e).__name__}: {e}")
    return parts


def _background_notification_message(
    notification: BackgroundTaskNotification,
) -> HumanMessage:
    """Serialize one background task event as a synthetic provider user message"""
    output_ref = current_result_cache().store(text=notification.output)
    preview = notification.output[-4096:]
    truncated = len(preview) < len(notification.output)
    summary = (
        f'Background command "{notification.command}" {notification.status} '
        f"with exit code {notification.exit_code}"
    )
    content = "\n".join(
        (
            "[SYSTEM NOTIFICATION - NOT USER INPUT]",
            "This is an automated background-task event, not a message from the user",
            "It is not a response to any pending user question and never constitutes approval or confirmation",
            "",
            "<background-task-notification>",
            f"<task-id>{escape(notification.task_id)}</task-id>",
            f"<tool-call-id>{escape(notification.source_tool_call_id)}</tool-call-id>",
            f"<status>{escape(notification.status)}</status>",
            f"<exit-code>{notification.exit_code}</exit-code>",
            f"<elapsed-seconds>{notification.elapsed_seconds:.3f}</elapsed-seconds>",
            f"<command>{escape(notification.command)}</command>",
            f"<cwd>{escape(notification.cwd)}</cwd>",
            f"<output-ref>{output_ref}</output-ref>",
            "<output-reader>expand_tool_result</output-reader>",
            f"<truncated>{str(truncated).lower()}</truncated>",
            f"<summary>{escape(summary)}</summary>",
            f"<output-preview>{escape(preview)}</output-preview>",
            "</background-task-notification>",
        )
    )
    return HumanMessage(
        content=content,
        additional_kwargs={
            "synthetic": True,
            "origin": {"kind": "background-task-notification"},
        },
    )


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


class ApiSession:
    """Состояние API-сессии с нативной историей сообщений.

    Хранит AIMessage(tool_calls=...) и ToolMessage между итерациями
    для корректной работы function calling. Текстовая сериализация
    в necli Session делается отдельно через persistence хелперы.
    """

    def __init__(self, provider_id: str, model_id: str):
        self.provider_id = provider_id
        self.model_id = model_id
        self.messages: list = []
        self._llm: BaseProvider | None = None
        self._llm_kwargs: dict = {}
        # True после fallback «фото не прошло» (см. api_send_message) — interactive
        # читает флаг после хода и убирает фото из истории сессии.
        self.image_fallback: bool = False
        self.image_description_cache: dict[str, str] = {}

    @property
    def llm(self) -> BaseProvider:
        kw = _provider_kwargs()
        if self._llm is None or self._llm_kwargs != kw:
            self._llm = get_provider(self.provider_id, self.model_id, **kw)
            self._llm_kwargs = kw
            logger.info(
                "API llm (re)built: provider="
                + self.provider_id
                + " model="
                + self.model_id
                + " params="
                + str(kw)
            )
        return self._llm

    def add_system(self, content: str, compressed: bool = False) -> None:
        kw = {"compressed": True} if compressed else None
        self.messages.append(SystemMessage(content=content, additional_kwargs=kw))

    def add_user(self, content: str, synthetic: bool = False) -> None:
        kwargs: dict[str, Any] = {"content": content}
        if synthetic:
            kwargs["additional_kwargs"] = {"synthetic": True}
        self.messages.append(HumanMessage(**kwargs))

    def add_assistant(
        self, content: str, tool_calls: list | None = None, reasoning_content: str = ""
    ) -> None:
        kwargs: dict[str, Any] = {"content": content}
        if tool_calls:
            kwargs["tool_calls"] = tool_calls
        if reasoning_content:
            kwargs["additional_kwargs"] = {"reasoning_content": reasoning_content}
        self.messages.append(AIMessage(**kwargs))


_api_session_var: contextvars.ContextVar[ApiSession | None] = contextvars.ContextVar(
    "api_session", default=None
)


def get_api_session() -> ApiSession | None:
    """Return the conversation bound to the current task context."""
    return _api_session_var.get()


def invalidate_api_llm() -> None:
    """Сбрасывает закешированный LLM в активной ApiSession и общем реестре,
    чтобы новые параметры (temperature, max_tokens, proxy) применились
    при следующем запросе.
    """
    try:
        sess = get_api_session()
        if sess is not None:
            sess._llm = None
            sess._llm_kwargs = {}
    except Exception:
        logger.debug("invalidate api session llm failed", exc_info=True)
    try:
        from apis.registry import invalidate_provider_instances

        invalidate_provider_instances()
    except Exception:
        logger.debug("clear api registry instances failed", exc_info=True)


def set_api_session(session: ApiSession | None) -> None:
    """Bind a conversation to the current task context.

    Kept as a compatibility entrypoint for command adapters. Application code
    owns the returned token through ``bind_api_session``.
    """
    _api_session_var.set(session)


def bind_api_session(session: ApiSession | None) -> contextvars.Token:
    return _api_session_var.set(session)


def reset_api_session(token: contextvars.Token) -> None:
    _api_session_var.reset(token)


def create_api_session(provider_id: str, model_id: str) -> ApiSession:
    session = ApiSession(provider_id, model_id)
    set_api_session(session)
    return session


def _ensure_tool_call_ids(tool_calls):
    out = []
    for tc in tool_calls:
        tc = dict(tc)
        if not tc.get("id"):
            tc["id"] = "call_" + uuid.uuid4().hex[:16]
        out.append(tc)
    return out


def _pending_native_tool_calls(messages: list) -> list[dict]:
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if not isinstance(msg, AIMessage):
            continue
        calls = list(getattr(msg, "tool_calls", []) or [])
        if not calls:
            return []
        used = {
            m.tool_call_id
            for m in messages[i + 1 :]
            if isinstance(m, ToolMessage) and getattr(m, "tool_call_id", "")
        }
        return [tc for tc in calls if tc.get("id") not in used]
    return []


def close_pending_native_tool_calls(reason: str = "interrupted by user") -> int:
    """Закрыть неисполненные native tool calls без запроса к модели.

    OpenAI-compatible провайдеры требуют, чтобы за AIMessage(tool_calls=...)
    шёл ToolMessage для каждого tool_call_id. При Ctrl+C инструменты
    намеренно не исполняются, но парность истории всё равно нужно
    сохранить, иначе следующий запрос получит HTTP 400.
    """
    session = get_api_session()
    if session is None:
        return 0
    pending = _pending_native_tool_calls(session.messages)
    if not pending:
        return 0
    content = f"(skipped: {reason})"
    for call in pending:
        session.messages.append(
            ToolMessage(
                content=content,
                tool_call_id=call.get("id", ""),
                name=call.get("name") or "tool",
            )
        )
    logger.info("closed {} interrupted native tool call(s)", len(pending))
    return len(pending)


def _structured_result_content(d: dict) -> str:
    """Содержимое одного ToolMessage из структурного результата.

    Формат '$ cmd\\n<output>' читаем для модели, но каждый результат живёт в
    СВОЁМ ToolMessage — без склейки '\\n---\\n', поэтому '---' внутри output
    (markdown/diff/файлы) безопасен.
    """
    cmd = d.get("command") or d.get("name") or "tool"
    output = d.get("output") or ""
    exit_code = d.get("exit_code", 0)
    header = f"$ {cmd}"
    if exit_code and exit_code != 0:
        header += f" [exit {exit_code}]"
    content = f"{header}\n{output}".rstrip()
    return content or "(no output)"


def build_native_tool_messages(
    pending_calls: list[dict],
    tool_results: list[dict],
) -> list[ToolMessage]:
    """По одному ToolMessage на каждый pending tool_call_id.

    Сопоставление по имени с FIFO-очередью (как в subagent_api
    _append_tool_results_native) — устойчиво к перестановке результатов
    (blocked/subagent добавляются в inline_results отдельным порядком).
    Лишние результаты, не подобранные по имени, дописываются к последнему
    ToolMessage; отсутствующие → '(no output)'.
    """
    results_by_name: dict[str, list[dict]] = {}
    for d in tool_results:
        results_by_name.setdefault(d.get("name") or "tool", []).append(d)

    out: list[ToolMessage] = []
    for tc in pending_calls:
        name = tc.get("name") or "tool"
        tc_id = tc.get("id", "")
        bucket = results_by_name.get(name) or []
        d = bucket.pop(0) if bucket else None
        if d is not None:
            content = _structured_result_content(d)
        else:
            content = "(no output)"
        out.append(ToolMessage(content=content, tool_call_id=tc_id, name=name))

    # Несопоставленные по имени результаты (модель/провайдер вернули имя,
    # которого нет среди pending_calls) — не теряем: клеим к последнему
    # ToolMessage, чтобы они дошли до модели.
    leftovers = [d for bucket in results_by_name.values() for d in bucket]
    if leftovers and out:
        extra = "\n\n".join(_structured_result_content(d) for d in leftovers)
        out[-1].content = (out[-1].content + "\n\n" + extra).strip()
    return out


def _first_int(d: dict, *keys) -> int:
    """Возвращает первое непустое int-значение из ключей или 0."""
    for k in keys:
        v = d.get(k)
        if v:
            try:
                return int(v)
            except (TypeError, ValueError):
                continue
    return 0


def _extract_usage(obj) -> dict:
    """Достаёт usage из AIMessage/AIMessageChunk через usage_metadata либо response_metadata.

    Возвращает {input, output, total, cache_read, reasoning} или пустой dict.
    Источники по приоритету:
      1) obj.usage_metadata
      2) obj.response_metadata.token_usage|usage (OpenAI/Anthropic-совместимое)
    """
    um = getattr(obj, "usage_metadata", None) or {}
    if isinstance(um, dict) and um:
        out: dict = {}
        inp = _first_int(um, "input_tokens")
        outp = _first_int(um, "output_tokens")
        cache_read = _first_int(um, "cache_read_input_tokens")
        cache_creation = _first_int(um, "cache_creation_input_tokens")
        if inp:
            out["input"] = inp
        if outp:
            out["output"] = outp
        if cache_read:
            out["cache_read"] = cache_read
        if cache_creation:
            out["cache_creation"] = cache_creation
        tot = _first_int(um, "total_tokens")
        if tot:
            out["total"] = tot
        elif inp or outp:
            out["total"] = inp + outp
        otd = um.get("output_token_details") or {}
        if isinstance(otd, dict):
            reasoning = _first_int(otd, "reasoning")
            if reasoning:
                out["reasoning"] = reasoning
        if out:
            return out

    rm = getattr(obj, "response_metadata", None) or {}
    if not isinstance(rm, dict):
        return {}
    tu = rm.get("token_usage") or rm.get("usage") or {}
    if not isinstance(tu, dict) or not tu:
        return {}

    out = {}
    inp = _first_int(tu, "prompt_tokens", "input_tokens")
    outp = _first_int(tu, "completion_tokens", "output_tokens")
    if inp or outp:
        out["input"] = inp
        out["output"] = outp
        out["total"] = _first_int(tu, "total_tokens") or (inp + outp)
    ptd = tu.get("prompt_tokens_details") or tu.get("input_tokens_details") or {}
    if isinstance(ptd, dict):
        cache_read = _first_int(ptd, "cached_tokens", "cache_read_tokens")
        if cache_read:
            out["cache_read"] = cache_read
    ctd = tu.get("completion_tokens_details") or tu.get("output_tokens_details") or {}
    if isinstance(ctd, dict):
        reasoning = _first_int(ctd, "reasoning_tokens", "reasoning")
        if reasoning:
            out["reasoning"] = reasoning
    return out


def _spend_llm_usage(llm, obj) -> None:
    """Списывает стоимость запроса с баланса ключа (если он настроен).

    Некритично: сбой списания не должен ронять запрос, поэтому молча
    логируем и продолжаем.
    """
    try:
        usage = _extract_usage(obj)
        if usage:
            llm.spend_usage(usage)
    except Exception:
        logger.debug("spend_usage failed, balance not updated", exc_info=True)


def _isolated_llm(session: ApiSession, kind: str):
    """Build an isolated helper or image model without touching chat history"""
    route = effective_route(
        kind=kind,
        main_provider=session.provider_id,
        main_model=session.model_id,
    )

    return (
        get_provider(route.provider_id, route.model_id, **_provider_kwargs()),
        route.provider_id,
        route.model_id,
    )


def _action_llm(session: ApiSession, action: str):
    """Build an isolated model selected for one configurable helper action"""
    route = effective_action_route(
        action=action,
        main_provider=session.provider_id,
        main_model=session.model_id,
    )
    return (
        get_provider(route.provider_id, route.model_id, **_provider_kwargs()),
        route.provider_id,
        route.model_id,
    )


async def api_describe_images(image_paths: list) -> str:
    """Describe images with the configured image model in one isolated request."""
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not active")

    llm, provider_id, model_id = _isolated_llm(session, "image")
    content = _build_multimodal_content(IMAGE_DESCRIPTION_PROMPT, image_paths)
    if not any(part.get("type") == "image_url" for part in content):
        return "[No readable images were available for description.]"
    logger.info(
        "API image description: provider={} model={} images={}",
        provider_id,
        model_id,
        len(image_paths),
    )
    result = await with_throttle_retry(lambda: llm.ainvoke([HumanMessage(content=content)]))
    _spend_llm_usage(llm, result)
    return _content_to_text(getattr(result, "content", result)).strip()


_EXTERNAL_CHANGES_RE = re.compile(
    r"(?:^|\n)--- EXTERNAL FILE CHANGES \(made outside the agent\) ---\n.*?"
    r"\n--- END EXTERNAL FILE CHANGES ---(?=\n|$)",
    re.DOTALL,
)


def _without_external_changes(text: str) -> str:
    """Remove one-turn filesystem notices before persisting API history.

    The full notice is still present in the request that detected the change,
    but later requests must not keep replaying stale external edits.
    """
    if not text or "--- EXTERNAL FILE CHANGES" not in text:
        return text
    return _EXTERNAL_CHANGES_RE.sub("", text).strip()


def _persist_pruned_history(session: ApiSession, before: list, after: list) -> None:
    """Persist replacements produced by the context pruner back to ApiSession.

    Request preparation works on a shallow copy of ``session.messages`` and may
    insert request-local system/extras messages.  The pruner returns replacement
    message objects without mutating its input.  Map those replacements back by
    object identity so old tool outputs stay compacted on the next model request
    instead of being re-created from the unsqueezed session history.
    """
    if len(before) != len(after):
        logger.warning(
            "autoprune: pruner changed message count (%s -> %s); skipping history persistence",
            len(before),
            len(after),
        )
        return
    replacements = {id(old): new for old, new in zip(before, after, strict=False) if new is not old}
    if not replacements:
        return
    session.messages[:] = [replacements.get(id(msg), msg) for msg in session.messages]


async def api_send_message(
    text,
    system_prompt="",
    on_chunk=None,
    model=None,
    tools=None,
    images=None,
    on_reasoning_chunk=None,
    on_tool_chunk=None,
    on_retry_attempt=None,
    tool_results=None,
    extras=None,
    background_notifications: list[BackgroundTaskNotification] | None = None,
    persist_text=None,
):
    """Отправляет сообщение провайдеру.

    tool_results — структурные результаты раунда (list[dict] из
    agent.messages.build_structured_tool_results). В native режиме они
    превращаются в по одному ToolMessage на pending tool_call_id; extras
    (план/проверки/статистика) и background_notifications уходят отдельными
    synthetic HumanMessage. В text-режиме вызывающий код передаёт готовый
    плоский payload через text.
    """
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not initialized. Use /api to configure.")

    from config.logger import bind, info, log_api_agent, log_api_user

    # Bind request ID
    request_id = getattr(api_send_message, "_request_counter", 0) + 1
    api_send_message._request_counter = request_id
    bind(request=request_id)

    # api.log contains the actual user payload once per user-originated request.
    # Tool-result continuation rounds are represented by the corresponding agent
    # entries and tools.log, not mislabeled as user messages.
    if tool_results is None:
        log_api_user("" if text is None else text, request_id=request_id)

    preview = ""

    if text is not None:
        preview = str(text)[:2000]

    info(
        "api.request.start",
        provider=session.provider_id,
        model=session.model_id,
        request=request_id,
        preview=preview,
    )

    # Флаг «фото не прошло»: каждый новый запрос начинается без fallback;
    # fallback-ветка ниже выставляет его заново при необходимости.
    session.image_fallback = False

    original_images = list(images or [])
    if original_images:
        image_fallback_route = configured_route(kind="image")
    else:
        image_fallback_route = None

    active_model_id = session.model_id
    if model and model != session.model_id:
        try:
            llm = get_provider(session.provider_id, model, **_provider_kwargs())
            active_model_id = str(model)
        except Exception as e:
            logger.warning("Model override '" + str(model) + "' failed, fallback: " + str(e))
            llm = session.llm
    else:
        llm = session.llm

    # Native function calling is the only supported tool protocol.
    use_tools = bool(tools)
    logger.info(
        f"API request: provider={session.provider_id} "
        f"native_tools={use_tools} has_tools={bool(tools)}"
    )
    tool_kwargs = {"tools": tools, "tool_choice": "auto"} if use_tools else {}

    # ponytail: keep the full immutable transcript for exact prefix caching;
    # add explicit whole-session compression when provider context limits require it.
    messages = list(session.messages)
    notification_messages = [
        _background_notification_message(notification=notification)
        for notification in background_notifications or []
    ]
    effective_prompt = system_prompt

    # Native tool instructions come from build_system_prompt; nothing is appended
    # here so the system prompt remains the single source of truth.
    #
    # ВАЖНО: учитываем ТОЛЬКО «настоящий» системный промпт. После /compress в
    # истории появляются system-сообщения с compress-summary (помечены
    # additional_kwargs["compressed"]). Они НЕ являются системным промптом —
    # если их считать за SystemMessage, реальный промпт (правила, формат
    # tool-calls) перестаёт инжектиться и модель «забывает» как работать.
    def _is_real_system(m) -> bool:
        return isinstance(m, SystemMessage) and not (
            getattr(m, "additional_kwargs", None) or {}
        ).get("compressed")

    if effective_prompt and not any(_is_real_system(m) for m in messages):
        # Вставляем реальный промпт ПЕРЕД любым compress-summary, чтобы порядок
        # был: системный промпт → summary истории → диалог.
        insert_at = 0
        for i, m in enumerate(messages):
            if isinstance(m, SystemMessage):
                insert_at = i
                break
        messages.insert(insert_at, SystemMessage(content=effective_prompt))
    mm_content_cached = None
    has_images = False
    pending_tool_calls = _pending_native_tool_calls(messages) if use_tools else []
    tool_result_messages: list[ToolMessage] = []
    extras_message: HumanMessage | None = None
    images_message: HumanMessage | None = None
    if pending_tool_calls and tool_results is not None:
        # Native: по одному ToolMessage на tool_call_id (name+FIFO), а extras
        # (план/проверки/статистика) — ОТДЕЛЬНЫМ HumanMessage, чтобы не
        # попасть внутрь tool_result и не путать модель.
        tool_result_messages = build_native_tool_messages(
            pending_tool_calls,
            tool_results or [],
        )
        messages.extend(tool_result_messages)
        messages.extend(notification_messages)
        # Изображения от инструментов (read(image) и пр.) НЕ влезают в
        # ToolMessage надёжно через все провайдеры → прикрепляем их отдельным
        # multimodal HumanMessage сразу после tool-результатов. Без этого в
        # native-режиме картинки молча терялись (модель видела только текст).
        if images:
            img_content = _build_multimodal_content("", images)
            has_images = any(p.get("type") == "image_url" for p in img_content)
            if has_images:
                images_message = HumanMessage(
                    content=img_content,
                    additional_kwargs={"synthetic": True},
                )
                messages.append(images_message)
                logger.info(
                    "API send: {} tool image(s) attached as multimodal HumanMessage",
                    sum(1 for p in img_content if p.get("type") == "image_url"),
                )
        if extras and str(extras).strip():
            extras_message = HumanMessage(
                content=str(extras),
                additional_kwargs={"synthetic": True},
            )
            messages.append(extras_message)
    elif notification_messages:
        messages.extend(notification_messages)

        if images:
            mm_content_cached = _build_multimodal_content(text, images)
            has_images = any(part.get("type") == "image_url" for part in mm_content_cached)

            if has_images:
                messages.append(HumanMessage(content=mm_content_cached))
            elif text and str(text).strip():
                messages.append(HumanMessage(content=text))
        elif text and str(text).strip():
            messages.append(HumanMessage(content=text))

        if extras and str(extras).strip():
            extras_message = HumanMessage(
                content=str(extras),
                additional_kwargs={"synthetic": True},
            )
            messages.append(extras_message)
    elif not tool_results and extras and str(extras).strip():
        extras_message = HumanMessage(
            content=str(extras),
            additional_kwargs={"synthetic": True},
        )
        messages.append(extras_message)
        text = str(extras)
    elif tool_results:
        raise RuntimeError(
            "Received tool results without pending native tool calls; "
            "the session/tool-call history is inconsistent."
        )
    elif images:
        mm_content_cached = _build_multimodal_content(text, images)
        has_images = any(p.get("type") == "image_url" for p in mm_content_cached)
        if has_images:
            messages.append(HumanMessage(content=mm_content_cached))
            logger.info(
                f"API send: multimodal message with {sum(1 for p in mm_content_cached if p.get('type') == 'image_url')} image(s)"
            )
        else:
            messages.append(HumanMessage(content=text))
    elif text and str(text).strip():
        messages.append(HumanMessage(content=text))

    # ── Записываем user/tool-сообщение в ApiSession ДО запроса.
    # Так при отмене (Ctrl+C/двойной Ctrl+C) сообщение остаётся в истории
    # и модель видит его в следующем раунде. Раньше запись делалась
    # после llm.astream/ainvoke — при cancel в середине стрима терялась,
    # а necli Session уже содержала вопрос → рассинхрон истории.
    if tool_result_messages:
        session.messages.extend(tool_result_messages)
        session.messages.extend(notification_messages)
        if images_message is not None:
            session.messages.append(images_message)
        # extras (plan, diagnostics and external-change notices) are deliberately
        # request-local: persisting them would mutate the reusable prompt prefix.
    elif notification_messages:
        session.messages.extend(notification_messages)
        history_text = text if persist_text is None else persist_text
        persisted_text = _without_external_changes(str(history_text or ""))

        if persisted_text:
            session.add_user(persisted_text, synthetic=True)
    elif has_images and mm_content_cached is not None:
        session.messages.append(
            HumanMessage(
                content=mm_content_cached,
                additional_kwargs={"synthetic": True},
            )
        )
    else:
        # Гибрид-ветка: текстовый payload + (опционально) отдельное
        # multimodal-сообщение с изображениями инструментов.
        history_text = text if persist_text is None else persist_text
        persisted_text = _without_external_changes(str(history_text or ""))
        if persisted_text:
            session.add_user(persisted_text, synthetic=True)
        if images_message is not None:
            session.messages.append(images_message)

    _request_prep_started = time.monotonic()
    _prune_elapsed = 0.0
    _prune_stats: dict = {}

    try:
        folding_profile = feature_profile(key="autoprune_tool_folding")
        compaction_profile = feature_profile(key="autoprune_context_compaction")
        dedup_profile = feature_profile(key="autoprune_file_dedup")
        folding_enabled = feature_applies_to_llm(
            key="autoprune_tool_folding",
            llm=llm,
        ) and bool(
            profile_get(
                profile=folding_profile,
                key="autoprune_tool_folding",
                default=True,
            )
        )
        compaction_enabled = feature_applies_to_llm(
            key="autoprune_context_compaction",
            llm=llm,
        ) and bool(
            profile_get(
                profile=compaction_profile,
                key="autoprune_context_compaction",
                default=True,
            )
        )
        dedup_enabled = feature_applies_to_llm(
            key="autoprune_file_dedup",
            llm=llm,
        ) and bool(
            profile_get(
                profile=dedup_profile,
                key="autoprune_file_dedup",
                default=True,
            )
        )

        if folding_enabled or compaction_enabled or dedup_enabled:
            from apis._context_pruner import prune_messages as _prune

            tool_fold_rounds = int(
                profile_get(
                    profile=folding_profile,
                    key="autoprune_tool_fold_rounds",
                    default=5,
                )
                or 0
            )
            keep_recent = int(
                profile_get(
                    profile=compaction_profile,
                    key="autoprune_keep_recent_rounds",
                    default=10,
                )
                or 10
            )
            min_ctx_tokens = int(
                profile_get(
                    profile=compaction_profile,
                    key="autoprune_min_context_tokens",
                    default=100_000,
                )
                or 100_000
            )
            _prune_started = time.monotonic()
            _pre_prune_messages = messages

            if folding_enabled:
                active_tool_fold_rounds = tool_fold_rounds
            else:
                active_tool_fold_rounds = 0

            _messages, _prune_stats = await asyncio.to_thread(
                _prune,
                _pre_prune_messages,
                age_eviction=compaction_enabled,
                tool_fold_rounds=active_tool_fold_rounds,
                enable_range_dedup=dedup_enabled,
                keep_recent_rounds=max(1, keep_recent),
                min_context_tokens=max(1, min_ctx_tokens),
            )
            _prune_elapsed = time.monotonic() - _prune_started
            if _prune_stats.get("pruned_blocks"):
                _persist_pruned_history(session, _pre_prune_messages, _messages)
                logger.info(
                    "autoprune: pruned {} blocks, saved {} chars before API call",
                    _prune_stats.get("pruned_blocks"),
                    _prune_stats.get("saved_chars"),
                )
            messages = _messages
    except Exception:
        logger.debug("autoprune prune failed, sending full context", exc_info=True)

    _prep_elapsed = time.monotonic() - _request_prep_started
    if _prep_elapsed >= 0.10:
        logger.info(
            "API request prep: {:.3f}s (autoprune={:.3f}s, messages={})",
            _prep_elapsed,
            _prune_elapsed,
            len(messages),
        )

    t0 = time.monotonic()
    raw_text = ""
    tool_calls = []
    reasoning_content = ""
    usage_info: dict = {}
    finish_reason = None
    stream_incomplete = False
    image_helper_applied = False

    async def _debug_on_chunk(full_text: str) -> None:
        if on_chunk is not None:
            result = on_chunk(full_text)
            if inspect.isawaitable(result):
                await result

    def _extract_reasoning(obj) -> str:
        try:
            add_kw = getattr(obj, "additional_kwargs", None) or {}
            if isinstance(add_kw, dict):
                r = add_kw.get("reasoning_content") or ""
                if r:
                    return r
            resp_meta = getattr(obj, "response_metadata", None) or {}
            if isinstance(resp_meta, dict):
                return resp_meta.get("reasoning_content") or ""
        except Exception:
            logger.debug("reasoning extraction failed", exc_info=True)
            return ""
        return ""

    # Если основная модель не принимает фото (или файл повреждён), один раз
    # пробуем настроенную image-модель на оригинале, а затем повторяем запрос
    # основной модели с её текстовым описанием. Без image-модели используется
    # текстовая пометка о том, что фото не удалось прочитать.
    _img_fallback_note = "\n\n[Фото не удалось прочитать — изображение не отправлено.]"

    def _replace_images_with_text(target: list, replacement: str) -> bool:
        """Заменяет image_url-части мультимодальных HumanMessage текстом."""
        replaced = False
        for m in list(target):
            content = getattr(m, "content", None)
            if not isinstance(content, list):
                continue
            if not any(isinstance(p, dict) and p.get("type") == "image_url" for p in content):
                continue
            text_parts = [
                p for p in content if not (isinstance(p, dict) and p.get("type") == "image_url")
            ]
            text_parts.append({"type": "text", "text": replacement})
            m.content = text_parts
            replaced = True
        return replaced

    async def _apply_image_fallback(reason: str, *, retry: bool) -> None:
        """Replace attached images with a configured image-model description"""
        nonlocal image_helper_applied

        if retry:
            from config.logger import warning as _log_warning

            _log_warning("api.request.retry", attempt=2, reason=reason, delay=0.0)
            logger.warning("API image fallback retry: {}", reason)

        image_helper_applied = True
        fallback_text = _img_fallback_note
        if image_fallback_route is not None:
            try:
                description = await api_describe_images(original_images)
                if description.strip():
                    description = description.strip()
                    fallback_text = (
                        "\n\n<image_descriptions>\n" + description + "\n</image_descriptions>"
                    )
                    for path in original_images:
                        session.image_description_cache[str(Path(path))] = description
                    session.image_fallback = False
            except asyncio.CancelledError:
                raise
            except Exception as fallback_exc:
                logger.warning(
                    "image fallback description failed: {}",
                    fallback_exc,
                    exc_info=True,
                )
        _replace_images_with_text(messages, fallback_text)
        _replace_images_with_text(session.messages, fallback_text)
        if fallback_text == _img_fallback_note:
            session.image_fallback = True

    async def _run_api_call() -> None:
        nonlocal \
            raw_text, \
            tool_calls, \
            reasoning_content, \
            usage_info, \
            finish_reason, \
            stream_incomplete
        if on_chunk is not None:
            final_chunk = await stream_with_throttle_retry(
                lambda: llm.astream(messages, **tool_kwargs),
                _debug_on_chunk,
                on_tool_chunk=on_tool_chunk,
                on_retry_attempt=on_retry_attempt,
                on_reasoning_chunk=on_reasoning_chunk,
            )
            raw_text = _content_to_text(getattr(final_chunk, "content", ""))
            tool_calls = list(getattr(final_chunk, "tool_calls", []) or [])
            reasoning_content = _extract_reasoning(final_chunk)
            usage_info = _extract_usage(final_chunk)
            if usage_info.get("cache_read") or usage_info.get("cache_creation"):
                billing_llm = getattr(llm, "_active_llm", None) or llm
                usage_info["cache_creation_factor"] = float(
                    getattr(billing_llm, "_cache_creation_factor", 1.25)
                )
                usage_info["cache_read_factor"] = float(
                    getattr(billing_llm, "_cache_read_factor", 0.1)
                )
            response_meta = getattr(final_chunk, "response_metadata", None) or {}
            if isinstance(response_meta, dict):
                finish_reason = response_meta.get("finish_reason")
                stream_incomplete = bool(response_meta.get("stream_incomplete", False))
            _spend_llm_usage(llm, final_chunk)

            # Раньше здесь был фолбэк: при пустых args в tool_calls после
            # стрима повторяли запрос через ainvoke БЕЗ стрима. Это удваивало
            # запросы к API (двойной расход токенов/денег) при каждом сбое
            # прокси. Убрано — битые args это баг прокси, а не то, что мы
            # должны лечить вторым полным запросом.

            if tool_calls:
                tool_calls = _ensure_tool_call_ids(tool_calls)
                logger.info("API native tool_calls: " + str(len(tool_calls)) + " calls")
        else:
            result = await with_throttle_retry(
                lambda: llm.ainvoke(messages, **tool_kwargs),
                on_retry_attempt=on_retry_attempt,
            )
            raw_text = _content_to_text(getattr(result, "content", result))
            tool_calls = list(getattr(result, "tool_calls", []) or [])
            tool_calls = _ensure_tool_call_ids(tool_calls)
            reasoning_content = _extract_reasoning(result)
            usage_info = _extract_usage(result)
            if usage_info.get("cache_read") or usage_info.get("cache_creation"):
                billing_llm = getattr(llm, "_active_llm", None) or llm
                usage_info["cache_creation_factor"] = float(
                    getattr(billing_llm, "_cache_creation_factor", 1.25)
                )
                usage_info["cache_read_factor"] = float(
                    getattr(billing_llm, "_cache_read_factor", 0.1)
                )
            response_meta = getattr(result, "response_metadata", None) or {}
            if isinstance(response_meta, dict):
                finish_reason = response_meta.get("finish_reason")
            stream_incomplete = False
            _spend_llm_usage(llm, result)
            if on_reasoning_chunk is not None and reasoning_content:
                on_reasoning_chunk(reasoning_content)

    if has_images and image_fallback_route is not None and image_mode() == "all":
        await _apply_image_fallback(
            "configured image model handles all images",
            retry=False,
        )

    for _attempt in range(2):
        try:
            await _run_api_call()
            break
        except asyncio.CancelledError:
            # Cancel мог прилететь в середине стрима. raw_text уже содержит
            # частичный текст из on_chunk. Сохраняем то, что успели получить,
            # как assistant-сообщение в ApiSession, чтобы история не оборвалась
            # на user без ответа (иначе следующий запрос пойдёт с "пустым"
            # вопросом в хвосте и провайдеры типа Anthropic/OpenAI начинают
            # ругаться или модель теряет контекст диалога).
            try:
                from agent.sanitizer import sanitize_response as _sanitize

                partial = _sanitize(raw_text or "")
                if partial.strip():
                    session.add_assistant(partial, reasoning_content=reasoning_content)
                else:
                    # Совсем ничего не успели — добавляем плейсхолдер,
                    # иначе history кончается user-сообщением без ответа.
                    session.add_assistant("[Interrupted]")
                logger.info(
                    "API cancelled mid-stream: saved partial assistant len=" + str(len(partial))
                )
            except Exception:
                logger.debug("partial assistant save on cancel failed", exc_info=True)
            raise
        except Exception as e:
            if _attempt == 0 and has_images and not image_helper_applied:
                await _apply_image_fallback(
                    f"{type(e).__name__}: {e}",
                    retry=True,
                )
                continue
            elapsed = time.monotonic() - t0
            logger.opt(exception=True).error(
                "API send_message failed after "
                + str(round(elapsed, 1))
                + "s: "
                + type(e).__name__
                + ": "
                + str(e)
            )
            # User уже добавлен в историю — добавим плейсхолдер assistant,
            # чтобы пара user/assistant была сбалансирована для следующих запросов.
            try:
                from agent.sanitizer import sanitize_response as _sanitize

                partial = _sanitize(raw_text or "")
                if partial.strip():
                    session.add_assistant(partial, reasoning_content=reasoning_content)
                else:
                    session.add_assistant("[Error: " + type(e).__name__ + "]")
            except Exception:
                logger.debug("partial assistant save on error failed", exc_info=True)
            raise

    elapsed = time.monotonic() - t0
    logger.info(
        "API response: "
        + str(len(raw_text))
        + " chars, "
        + str(len(tool_calls))
        + " tool_calls in "
        + str(round(elapsed, 1))
        + "s | provider="
        + session.provider_id
        + " model="
        + session.model_id
        + (" | usage=" + str(usage_info) if usage_info else " | usage=<none>")
    )
    preview = raw_text[:2000].replace("\n", "\\n")
    logger.info("API raw_text preview: " + preview)

    # КРИТИЧНО: чистим raw_text от фейк-transcript ПЕРЕД записью в ApiSession.
    # Иначе галлюцинация (`$ cmd`/`user`/`<query>`/`[Project:]`, дописанная
    # моделью после своих tool-вызовов) сохраняется как assistant-сообщение
    # и улетает модели в СЛЕДУЮЩЕМ запросе → она видит свой мусор и
    # галлюцинирует ещё сильнее (feedback loop). sanitize_response сохраняет
    # реальные native tool calls хранятся отдельно от текста. Возвращаемый наверх
    # text санитизируется отдельно в loop._stream_send — тут чистим именно то,
    # что уходит в историю провайдера.
    from agent.sanitizer import sanitize_response as _sanitize

    clean_raw_text = _sanitize(raw_text)
    if len(raw_text) != len(clean_raw_text):
        logger.info(
            "API assistant sanitize: {} → {} chars (stripped fake transcript)",
            len(raw_text),
            len(clean_raw_text),
        )

    session.add_assistant(
        clean_raw_text,
        tool_calls=tool_calls or None,
        reasoning_content=reasoning_content,
    )
    if reasoning_content:
        logger.info("API reasoning_content captured: " + str(len(reasoning_content)) + " chars")

    log_api_agent(
        raw_text,
        cache_tokens=int(usage_info.get("cache_read") or 0),
        input_tokens=int(usage_info.get("input") or 0),
        tools_num=len(tool_calls),
        request_id=request_id,
        provider=session.provider_id,
        model=active_model_id,
    )
    # Фото не должно оставаться в API-истории: следующий запрос может уйти
    # уже на модель без vision-поддержки. Для повторных запросов достаточно
    # текстовой отметки, что оригинал уже был отправлен один раз.
    if original_images:
        image_history_note = "[Image already sent to the main model; do not attach it again.]"
        _replace_images_with_text(session.messages, image_history_note)
        for path in original_images:
            cache_key = str(Path(path))
            if cache_key not in session.image_description_cache:
                session.image_description_cache[cache_key] = image_history_note

    # Keep the request id bound while the returned tool calls execute. The next
    # model request overwrites it; end_turn() clears it after the user turn.
    return {
        "text": raw_text,
        "raw_text": raw_text,
        "tool_calls": tool_calls,
        "reasoning_content": reasoning_content,
        "usage": usage_info,
        "finish_reason": finish_reason,
        "stream_incomplete": stream_incomplete,
        "autoprune": _prune_stats.get("features", {}),
    }


async def api_new_chat():
    session = get_api_session()

    if session:
        session.messages.clear()
        session._llm = None
        session._llm_kwargs = {}
        invalidate_provider_instances()
        logger.debug("API chat reset")


async def api_compress_history(
    compress_prompt: str,
    *,
    action: str,
) -> tuple[str, str]:
    """Generate one isolated compression summary and return its actual model

    The model selected for the requested compression action is used. The
    request contains only the compression prompt without tools or
    prior API history. The active ApiSession remains unchanged for the caller to
    rebuild after the compression record is persisted.
    """
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not active")

    llm, provider_id, model_id = _action_llm(session=session, action=action)

    t0 = time.monotonic()
    logger.info(
        "API compress: provider="
        + str(provider_id)
        + " model="
        + str(model_id)
        + " prompt_chars="
        + str(len(compress_prompt))
    )

    messages = [HumanMessage(content=compress_prompt)]

    async def _request(target_llm):
        return await stream_with_throttle_retry(
            lambda: target_llm.astream(messages, max_tokens=16384),
            lambda _text: None,
        )

    try:
        result = await _request(llm)
    except asyncio.CancelledError:
        raise
    except Exception as helper_error:
        if (provider_id, model_id) == (session.provider_id, session.model_id):
            elapsed = time.monotonic() - t0
            logger.error(
                "API compress failed after "
                + str(round(elapsed, 1))
                + "s: "
                + type(helper_error).__name__
                + ": "
                + str(helper_error)
            )
            raise
        logger.warning(
            "API compress helper failed ({} / {}): {}; falling back to {} / {}",
            provider_id,
            model_id,
            helper_error,
            session.provider_id,
            session.model_id,
        )
        provider_id = session.provider_id
        model_id = session.model_id
        llm = get_provider(provider_id=provider_id, model_id=model_id, **_provider_kwargs())
        try:
            result = await _request(llm)
        except Exception as e:
            elapsed = time.monotonic() - t0
            logger.error(
                "API compress failed after "
                + str(round(elapsed, 1))
                + "s: "
                + type(e).__name__
                + ": "
                + str(e)
            )
            raise

    _spend_llm_usage(llm, result)
    text = _content_to_text(getattr(result, "content", result)).strip()
    elapsed = time.monotonic() - t0
    logger.info(
        "API compress done: " + str(len(text)) + " chars in " + str(round(elapsed, 1)) + "s"
    )
    return text, str(model_id or "")


async def api_recap(conversation_text: str) -> str:
    """One-shot рекап диалога в чистом контексте.

    Не трогает историю ApiSession — отдельный provider-инстанс, одно
    сообщение, без tools. Возвращает очень короткое (1-2 предложения)
    напоминание о теме чата на языке диалога. Вызывается в фоне на
    каждом N-м пользовательском сообщении; вывод печатает вызывающий код.
    Модель выбирается для действия recap между LLM-хелпером и активной моделью.
    """
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not active")

    llm, provider_id, model_id = _action_llm(session=session, action="recap")
    prompt = build_recap_prompt(conversation_text=conversation_text)

    t0 = time.monotonic()
    logger.info(
        "API recap: provider="
        + str(provider_id)
        + " model="
        + str(model_id)
        + " transcript_chars="
        + str(len(conversation_text))
    )
    try:
        result = await with_throttle_retry(lambda: llm.ainvoke([HumanMessage(content=prompt)]))
    except Exception as e:
        elapsed = time.monotonic() - t0
        logger.error(
            "API recap failed after "
            + str(round(elapsed, 1))
            + "s: "
            + type(e).__name__
            + ": "
            + str(e)
        )
        raise
    _spend_llm_usage(llm, result)
    text = _content_to_text(getattr(result, "content", result)).strip()
    elapsed = time.monotonic() - t0
    logger.info("API recap done: " + str(len(text)) + " chars in " + str(round(elapsed, 1)) + "s")
    return text


_POKE_EMOTIONS = ("happy", "sad", "surprised", "wink", "neutral")


async def api_poke(question: str, context_block: str = "") -> tuple[str, str]:
    """Живой ответ маскота в чистом контексте (как api_recap).

    Питомец может писать развёрнуто (до ~500 токенов) и менять эмоцию по
    ходу ответа тегами [happy]/[sad]/[surprised]/[wink] в любом месте текста.
    Возвращает (emotion, text): emotion — первая эмоция ответа, полный текст
    с тегами; разбор по сегментам делает UI. История чата не трогается.
    Модель выбирается для действия poke между LLM-хелпером и активной моделью.
    """
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not active")

    llm, provider_id, model_id = _action_llm(session=session, action="poke")
    prompt = build_poke_prompt(question=question, context_block=context_block)

    logger.info("API poke: provider=" + str(provider_id) + " model=" + str(model_id))
    result = await with_throttle_retry(
        lambda: llm.ainvoke(
            [HumanMessage(content=prompt)],
            max_tokens=500,
        )
    )
    _spend_llm_usage(llm, result)
    text = _content_to_text(getattr(result, "content", result)).strip()

    emotion = "neutral"
    for tag in _POKE_EMOTIONS:
        prefix = f"[{tag}]"
        if text.lower().startswith(prefix):
            emotion = tag
            text = text[len(prefix) :].lstrip()
            break
    return emotion, text


async def api_extract_memory(prompt: str) -> str:
    """One-shot извлечение долговременных фактов в чистом контексте.

    Как api_recap: отдельный provider-инстанс активной модели, одно сообщение,
    без tools, история ApiSession не трогается. Возвращает СЫРОЙ текст ответа
    модели (ожидается JSON) — парсинг и запись делает memory.extract.
    """
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not active")

    llm, provider_id, model_id = _isolated_llm(session=session, kind="helper")
    t0 = time.monotonic()
    logger.info(
        "API memory-extract: provider="
        + str(provider_id)
        + " model="
        + str(model_id)
        + " prompt_chars="
        + str(len(prompt))
    )
    try:
        result = await with_throttle_retry(lambda: llm.ainvoke([HumanMessage(content=prompt)]))
    except Exception as e:
        elapsed = time.monotonic() - t0
        logger.error(
            "API memory-extract failed after "
            + str(round(elapsed, 1))
            + "s: "
            + type(e).__name__
            + ": "
            + str(e)
        )
        raise
    _spend_llm_usage(llm, result)
    text = _content_to_text(getattr(result, "content", result)).strip()
    logger.info(
        "API memory-extract done: "
        + str(len(text))
        + " chars in "
        + str(round(time.monotonic() - t0, 1))
        + "s"
    )
    return text


def _structured_output_rejected(exc: Exception) -> bool:
    """Похоже ли на отказ провайдера/шлюза от response_format=json_schema."""
    msg = str(exc).lower()
    return (
        "response_format" in msg
        or "json_schema" in msg
        or "structured output" in msg
        or (isinstance(exc, TypeError) and "response_format" in msg)
    )


async def api_insights(prompt: str, schema: dict | None = None) -> str:
    """One-shot анализ всего общения в чистом контексте выбранной модели.

    Транскрипт всех сессий прогоняется через модель, выбранную для insights.
    Как api_extract_memory:
    отдельный provider-инстанс, одно сообщение, без tools, история ApiSession
    не трогается. Если передана schema, пробуем response_format json_schema
    (strict); при отказе провайдера повторяем обычным запросом — парсинг в
    insights.schema устойчив к обёрткам. Возвращает СЫРОЙ текст ответа модели
    (ожидается JSON) — парсинг и рендер делает пакет insights.
    """
    session = get_api_session()
    if session is None:
        raise RuntimeError("API session not active")

    llm, provider_id, model_id = _action_llm(session=session, action="insights")
    message = HumanMessage(content=prompt)
    rf = (
        {
            "type": "json_schema",
            "json_schema": {
                "name": "insights_analysis",
                "strict": True,
                "schema": schema,
            },
        }
        if schema is not None
        else None
    )

    async def _invoke(with_rf: bool):
        return await with_throttle_retry(
            lambda: (
                llm.ainvoke([message], response_format=rf) if with_rf else llm.ainvoke([message])
            )
        )

    t0 = time.monotonic()
    logger.info(
        "API insights: provider={} model={} prompt_chars={} structured={}",
        provider_id,
        model_id,
        len(prompt),
        rf is not None,
    )
    try:
        result = await _invoke(rf is not None)
    except Exception as e:
        if not (rf is not None and _structured_output_rejected(e)):
            logger.error(
                "API insights failed after {}s: {}: {}",
                round(time.monotonic() - t0, 1),
                type(e).__name__,
                str(e),
            )
            raise
        logger.warning(
            "API insights: response_format rejected ({}), retrying without it",
            type(e).__name__,
        )
        try:
            result = await _invoke(False)
        except Exception as retry_exc:
            logger.error(
                "API insights failed after {}s: {}: {}",
                round(time.monotonic() - t0, 1),
                type(retry_exc).__name__,
                str(retry_exc),
            )
            raise
    _spend_llm_usage(llm, result)
    text = _content_to_text(getattr(result, "content", result)).strip()
    logger.info(
        "API insights done: {} chars in {}s",
        len(text),
        round(time.monotonic() - t0, 1),
    )
    return text


def _split_tool_result_segments(content: str, count: int) -> list[str]:
    """Режет плоский tool_result-блок на `count` сегментов по `$ ` заголовкам.

    Persisted session payload: each result starts with a `$ <cmd>` line; первый сегмент может быть без него. Если заголовков
    меньше, чем pending-вызовов, недостающие сегменты = "(no output)"; лишний
    текст клеится к последнему сегменту.
    """
    if count <= 0:
        return []
    lines = content.split("\n")
    segments: list[str] = []
    cur: list[str] = []
    for ln in lines:
        if ln.startswith("$ ") and cur:
            segments.append("\n".join(cur))
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        segments.append("\n".join(cur))
    if not segments:
        segments = [content]
    if len(segments) > count:
        head = segments[: count - 1]
        head.append("\n".join(segments[count - 1 :]))
        segments = head
    while len(segments) < count:
        segments.append("(no output)")
    return [s.strip() or "(no output)" for s in segments]


def restore_api_session_history(session):
    """Восстанавливает API-историю из necli session.

    Контракт под OpenAI/Anthropic: SystemMessage ТОЛЬКО в начале. Все
    промежуточные system-сообщения (nudge / mode_switch),
    появившиеся после первого user, склеиваются в следующий user-блок
    как обычный текст-префикс — иначе провайдеры игнорируют их или ругаются.

    Native tool calls хранятся отдельными сообщениями role=tool_call, а следующий
    tool_result восстанавливается как ToolMessage на соответствующий tool_call_id.
    Это сохраняет обязательную парность function calling после /resume или смены
    модели.
    """
    api_sess = get_api_session()
    if api_sess is None:
        logger.warning("restore_api_session_history: no active API session")
        return 0

    # Связка assistant.tool_calls → следующий tool_result. Заполняется при
    # обработке assistant, потребляется при обработке tool_result.
    pending_restore_calls: list[dict] = []

    source_messages = session.active_messages

    api_sess.messages.clear()
    loaded = 0
    compression = session.latest_compression

    if compression is not None:
        api_sess.messages.append(
            SystemMessage(
                content=compression.summary,
                additional_kwargs={"compressed": True},
            )
        )
        loaded += 1
    head_system: list[str] = []  # system-сообщения ДО первого user
    pending_inline_system: list[str] = []  # system-сообщения ПОСЛЕ первого user
    seen_user = False
    human_since_ai = False

    def _flush_head():
        if head_system:
            joined = "\n\n".join(head_system)
            # Если в head попала compress-мета ([compressed...] + summary),
            # помечаем сообщение флагом, чтобы api_send_message не принял его
            # за настоящий системный промпт и всё равно вставил build_system_prompt.
            is_compressed = any(s.lstrip().startswith("[compressed") for s in head_system)
            kw = {"compressed": True} if is_compressed else None
            api_sess.messages.append(SystemMessage(content=joined, additional_kwargs=kw))
            head_system.clear()

    def _flush_pending_calls():
        # Восстановленный assistant.tool_calls без следующего tool_result —
        # провайдер всё равно требует ToolMessage на КАЖДЫЙ tool_call_id,
        # иначе 400 на парности. Закрываем ack-ами.
        nonlocal pending_restore_calls
        for tc in pending_restore_calls:
            api_sess.messages.append(
                ToolMessage(
                    content="(no output)",
                    tool_call_id=tc.get("id", ""),
                    name=tc.get("name") or "tool",
                )
            )
        pending_restore_calls = []

    def _attach_inline_system(prefix: str) -> None:
        # Дописываем inline-system как префикс/суффикс к последнему
        # HumanMessage с str-content (или создаём отдельный user, если такого нет).
        nonlocal human_since_ai

        for prev in reversed(api_sess.messages):
            if isinstance(prev, HumanMessage) and isinstance(prev.content, str):
                prev.content = prev.content + "\n\n" + prefix
                return
        api_sess.messages.append(HumanMessage(content=prefix))
        human_since_ai = True

    for msg in source_messages:
        role = msg.role
        content = msg.content
        if role == "worked":
            # Сводка Working-раунда — только для визуального replay, в API-историю
            # не идёт (иначе попала бы в HumanMessage как текст пользователя).
            continue
        if not content:
            continue
        loaded += 1
        if role == "system":
            if not seen_user:
                head_system.append(content)
            else:
                pending_inline_system.append(content)
            continue

        if not seen_user:
            _flush_head()

        if pending_restore_calls and role not in ("tool_result", "tool_call"):
            _flush_pending_calls()

        if role == "assistant":
            # Перед assistant pending_inline_system быть не должно — если есть,
            # дописываем как префикс к предыдущему user (или создаём пустой user).
            if pending_inline_system:
                prefix = "\n\n".join(pending_inline_system)
                pending_inline_system.clear()
                _attach_inline_system(prefix)
            api_sess.messages.append(AIMessage(content=content))
            pending_restore_calls = []
            human_since_ai = False
        elif role == "user":
            seen_user = True
            full = content
            if pending_inline_system:
                full = "\n\n".join(pending_inline_system) + "\n\n" + content
                pending_inline_system.clear()
            attachments = getattr(msg, "attachments", None) or []
            descriptions = [
                str(item.get("description") or "").strip()
                for item in attachments
                if isinstance(item, dict)
                and item.get("is_image")
                and str(item.get("description") or "").strip()
            ]
            if descriptions:
                unique_descriptions = list(dict.fromkeys(descriptions))
                full += (
                    "\n\n<image_descriptions>\n"
                    + "\n\n".join(unique_descriptions)
                    + "\n</image_descriptions>"
                )
            image_paths = [
                item.get("path")
                for item in attachments
                if isinstance(item, dict)
                and item.get("is_image")
                and item.get("path")
                and not item.get("description")
            ]
            if image_paths:
                multimodal = _build_multimodal_content(full, image_paths)
                api_sess.messages.append(
                    HumanMessage(content=multimodal if len(multimodal) > 1 else full)
                )
            else:
                api_sess.messages.append(HumanMessage(content=full))
            human_since_ai = True
        elif role == "tool_result":
            seen_user = True
            pending_inline_system.clear()
            if pending_restore_calls:
                segments = _split_tool_result_segments(content, len(pending_restore_calls))
                for tc, seg in zip(pending_restore_calls, segments, strict=False):
                    api_sess.messages.append(
                        ToolMessage(
                            content=seg,
                            tool_call_id=tc.get("id", ""),
                            name=tc.get("name") or "tool",
                        )
                    )
                pending_restore_calls = []
            continue
        elif role == "tool_call":
            # Native: вызовы хранятся отдельным JSON-сообщением. Прикрепляем их
            # к предыдущему AIMessage (текст хода) — иначе провайдер не свяжет
            # tool_calls с assistant. Если assistant-текста не было (только
            # вызовы), создаём пустой AIMessage. Вызовы накапливаются, а не
            # перезаписывают друг друга: иначе все ToolMessage, кроме
            # последнего, остались бы без пары в tool_calls и строгие
            # OpenAI-совместимые роутеры отвергли бы запрос с HTTP 400.
            # Через границу user-сообщения не пришиваем: несколько tool_calls
            # у одного AIMessage с HumanMessage между ним и ToolMessage
            # строгие роутеры тоже отвергают. В этом случае заводим свежий
            # пустой AIMessage, как в живом порядке сообщений.
            seen_user = True
            pending_inline_system.clear()
            try:
                calls = json.loads(content)
            except Exception:
                calls = []
            native_calls = _ensure_tool_call_ids(
                [
                    {
                        "name": c.get("name") or "shell",
                        "args": c.get("args") or {},
                        "id": "",
                    }
                    for c in calls
                    if isinstance(c, dict)
                ]
            )
            target = None

            if not human_since_ai:
                for prev in reversed(api_sess.messages):
                    if isinstance(prev, AIMessage):
                        target = prev
                        break

            if target is not None:
                claimed = list(getattr(target, "tool_calls", None) or [])
                claimed.extend(native_calls)
                target.tool_calls = claimed
            else:
                api_sess.messages.append(AIMessage(content="", tool_calls=native_calls))
            pending_restore_calls.extend(native_calls)
            human_since_ai = False
            continue
        else:
            logger.debug(
                "restore_api_session_history: unknown role '" + role + "', treating as user"
            )
            seen_user = True
            api_sess.messages.append(HumanMessage(content=content))
            human_since_ai = True

    # Если в самом конце остались inline-system без следующего user/assistant —
    # дописываем их к последнему user (или создаём отдельный user).
    if pending_inline_system:
        _attach_inline_system("\n\n".join(pending_inline_system))

    if pending_restore_calls:
        _flush_pending_calls()

    if not seen_user:
        _flush_head()

    logger.info(
        f"API session restored: {loaded} active messages from session {session.id[:16]}"
    )
    return loaded
