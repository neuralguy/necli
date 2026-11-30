import json
import uuid

from necli.application.attachment_context import append_attachment_context
from necli.application.conversation import ApiSession
from necli.application.model_images import _build_multimodal_content
from necli.application.prompts.runtime_events import (
    event_user_message,
    is_runtime_event,
    runtime_user_message,
)
from necli.application.sessions.session import Session
from necli.core.models.provider_messages import AIMessage, HumanMessage, SystemMessage, ToolMessage


def _ensure_tool_call_ids(tool_calls):
    """Add unique IDs to tool calls without an existing ID"""
    output = []

    for tool_call in tool_calls:
        tool_call = dict(tool_call)

        if not tool_call.get("id"):
            tool_call["id"] = "call_" + uuid.uuid4().hex[:16]

        output.append(tool_call)

    return output


def _pending_native_tool_calls(messages: list) -> list[dict]:
    """Return calls on the latest assistant message without matching results"""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]

        if not isinstance(message, AIMessage):
            continue

        calls = list(getattr(message, "tool_calls", []) or [])

        if not calls:
            return []

        used = {
            item.tool_call_id
            for item in messages[index + 1 :]
            if isinstance(item, ToolMessage) and getattr(item, "tool_call_id", "")
        }
        return [tool_call for tool_call in calls if tool_call.get("id") not in used]

    return []


def close_pending_native_tool_calls(*, api_session: ApiSession, reason: str = "interrupted by user") -> int:
    """Close pending native tool calls in the supplied model session"""
    pending = _pending_native_tool_calls(messages=api_session.messages)

    if not pending:
        return 0

    for call in pending:
        api_session.messages.append(
            ToolMessage(
                content=f"(skipped: {reason})",
                tool_call_id=call.get("id", ""),
                name=call.get("name") or "tool",
            )
        )

    return len(pending)


def _structured_result_content(result: dict) -> str:
    """Format a structured tool result as tool-message content"""
    content = (result.get("output") or "").rstrip()
    exit_code = result.get("exit_code", 0)

    if exit_code and exit_code != 0:

        if content:
            content = f"{content}\n[exit {exit_code}]"
        else:
            content = f"[exit {exit_code}]"

    return content or "(no output)"


def build_native_tool_messages(
    pending_calls: list[dict],
    tool_results: list[dict],
) -> list[ToolMessage]:
    """Match canonical results by call ID and legacy results by name in call order"""
    results_by_id: dict[str, dict] = {}
    results_by_name: dict[str, list[dict]] = {}

    for result in tool_results:
        record = result.get("execution_record")

        if record is not None:
            results_by_id[record["call"]["id"]] = result
        elif result.get("source_call_id"):
            results_by_id[result["source_call_id"]] = result
        else:
            results_by_name.setdefault(result.get("name") or "tool", []).append(result)

    output: list[ToolMessage] = []

    for tool_call in pending_calls:
        name = tool_call.get("name") or "tool"
        call_id = tool_call.get("id", "")
        result = results_by_id.pop(call_id, None)

        if result is None:
            bucket = results_by_name.get(name) or []

            if bucket:
                result = bucket.pop(0)

        content = "(no output)"

        if result is not None:
            content = _structured_result_content(result=result)
        additional_kwargs = {}

        if result is not None and result.get("execution_record") is not None:
            additional_kwargs["execution_record"] = result["execution_record"]

        output.append(
            ToolMessage(
                content=content,
                tool_call_id=call_id,
                name=name,
                additional_kwargs=additional_kwargs or None,
            )
        )

    leftovers = [*results_by_id.values(), *[item for bucket in results_by_name.values() for item in bucket]]

    if leftovers and output:
        extra = "\n\n".join(_structured_result_content(result=item) for item in leftovers)
        output[-1].content = (output[-1].content + "\n\n" + extra).strip()

    return output


def _split_tool_result_segments(content: str, count: int) -> list[str]:
    """Split legacy combined tool output into one segment per pending call"""
    if not content:
        return []

    lines = content.split("\n")
    segments: list[str] = []
    current: list[str] = []

    for line in lines:
        if line.startswith("$ ") and current:
            segments.append("\n".join(current))
            current = [line]
        else:
            current.append(line)

    if current:
        segments.append("\n".join(current))

    if not segments:
        segments = [content]

    if len(segments) > count:
        head = segments[: count - 1]
        head.append("\n".join(segments[count - 1 :]))
        segments = head

    while len(segments) < count:
        segments.append("(no output)")

    return [segment.strip() or "(no output)" for segment in segments]


def restore_api_session_history(*, session: Session, api_session: ApiSession) -> int:
    """Restore persisted messages into the supplied model session"""
    pending_restore_calls: list[dict] = []
    source_messages = session.active_messages
    api_session.messages.clear()
    loaded = 0
    compression = session.latest_compression

    if compression is not None:
        # Compression is model-written context data, not a new system instruction.
        api_session.messages.append(runtime_user_message("compressed_context", compression.summary))
        loaded += 1

    head_system: list[str] = []
    pending_inline_system: list[str] = []
    seen_user = False
    human_since_ai = False

    def flush_head() -> None:
        """Append collected leading system instructions"""
        if head_system:
            joined = "\n\n".join(head_system)
            is_compressed = any(item.lstrip().startswith("[compressed") for item in head_system)
            kwargs = None

            if is_compressed:
                kwargs = {"compressed": True}

            api_session.messages.append(SystemMessage(content=joined, additional_kwargs=kwargs))
            head_system.clear()

    def flush_pending_calls() -> None:
        """Close restored calls that have no persisted result"""
        nonlocal pending_restore_calls

        for tool_call in pending_restore_calls:
            api_session.messages.append(
                ToolMessage(
                    content="(skipped: cancelled by runtime)",
                    tool_call_id=tool_call.get("id", ""),
                    name=tool_call.get("name") or "tool",
                )
            )

        pending_restore_calls = []

    def attach_inline_system(prefix: str) -> None:
        """Attach intermediate instructions to a user message"""
        nonlocal human_since_ai

        for previous in reversed(api_session.messages):
            if isinstance(previous, HumanMessage) and isinstance(previous.content, str):
                previous.content = previous.content + "\n\n" + prefix
                return

        api_session.messages.append(HumanMessage(content=prefix))
        human_since_ai = True

    for message in source_messages:
        role = message.role
        content = message.content

        if role in {"worked", "background_result"}:
            continue

        attachments = getattr(message, "attachments", None) or []

        if not content and not (role == "user" and attachments) and role not in {"tool_result", "tool_call"}:
            continue

        loaded += 1

        if role == "system":
            if not seen_user:
                head_system.append(content)
            else:
                pending_inline_system.append(content)

            continue

        if not seen_user:
            flush_head()

        if pending_restore_calls and role not in ("tool_result", "tool_call"):
            flush_pending_calls()

        if role == "assistant":
            if pending_inline_system:
                prefix = "\n\n".join(pending_inline_system)
                pending_inline_system.clear()
                attach_inline_system(prefix)

            api_session.messages.append(AIMessage(content=content))
            pending_restore_calls = []
            human_since_ai = False

        elif role == "user":
            seen_user = True
            full = append_attachment_context(text=content, attachments=attachments)

            if pending_inline_system:
                full = "\n\n".join(pending_inline_system) + "\n\n" + full
                pending_inline_system.clear()

            descriptions = [
                str(item.get("description") or "").strip()
                for item in attachments
                if isinstance(item, dict)
                and item.get("is_image")
                and str(item.get("description") or "").strip()
            ]

            if descriptions:
                unique_descriptions = list(dict.fromkeys(descriptions))
                full += "\n\n<image_descriptions>\n" + "\n\n".join(unique_descriptions) + "\n</image_descriptions>"

            image_paths = [
                item.get("path")
                for item in attachments
                if isinstance(item, dict)
                and item.get("is_image")
                and item.get("path")
                and not item.get("description")
            ]

            if image_paths:
                multimodal = None
                if api_session.read_images is not None:
                    try:
                        multimodal = _build_multimodal_content(
                            text=full, image_paths=image_paths, read_images=api_session.read_images,
                        )
                    except (OSError, ValueError):
                        # A historical attachment may have been removed or become
                        # unreadable since the session was saved.
                        pass
                if multimodal is not None:
                    api_session.messages.append(HumanMessage(content=multimodal, additional_kwargs={"image_paths": image_paths}))
                else:
                    # Preserve the historical message without pretending that a
                    # missing image was successfully loaded.
                    notices = "\n".join(f"[Previous image attachment unavailable: {path}]" for path in image_paths)
                    api_session.messages.append(HumanMessage(content=f"{full}\n\n{notices}".strip()))
            else:
                api_session.messages.append(event_user_message(full) if getattr(message, "synthetic", False) and is_runtime_event(full) else HumanMessage(content=full))

            human_since_ai = True

        elif role == "tool_result":
            seen_user = True

            if pending_inline_system:
                attach_inline_system(prefix="\n\n".join(pending_inline_system))
                pending_inline_system.clear()

            if pending_restore_calls:
                structured_results = getattr(message, "tool_results", [])

                if structured_results:
                    api_session.messages.extend(
                        build_native_tool_messages(
                            pending_calls=pending_restore_calls,
                            tool_results=structured_results,
                        )
                    )
                else:
                    segments = _split_tool_result_segments(content=content, count=len(pending_restore_calls))

                    for tool_call, segment in zip(pending_restore_calls, segments, strict=False):
                        api_session.messages.append(
                            ToolMessage(
                                content=segment,
                                tool_call_id=tool_call.get("id", ""),
                                name=tool_call.get("name") or "tool",
                            )
                        )

                pending_restore_calls = []

            continue

        elif role == "tool_call":
            seen_user = True

            if pending_inline_system:
                attach_inline_system(prefix="\n\n".join(pending_inline_system))
                pending_inline_system.clear()

            calls = message.tool_calls

            if not calls:
                try:
                    calls = json.loads(s=content)
                except json.JSONDecodeError:
                    calls = []

            if not isinstance(calls, list):
                calls = []

            native_calls = _ensure_tool_call_ids(
                tool_calls=[
                    {
                        "name": item.get("name") or "shell",
                        "args": item.get("args") or {},
                        "id": item.get("id", ""),
                    }
                    for item in calls
                    if isinstance(item, dict)
                ]
            )
            target = None

            if not human_since_ai:
                for previous in reversed(api_session.messages):
                    if isinstance(previous, AIMessage):
                        target = previous
                        break

            if target is not None:
                claimed = list(getattr(target, "tool_calls", None) or [])
                claimed.extend(native_calls)
                target.tool_calls = claimed
            else:
                api_session.messages.append(AIMessage(content="", tool_calls=native_calls))

            pending_restore_calls.extend(native_calls)
            human_since_ai = False
            continue

        else:
            seen_user = True
            api_session.messages.append(HumanMessage(content=content))
            human_since_ai = True

    if pending_inline_system:
        attach_inline_system(prefix="\n\n".join(pending_inline_system))

    if pending_restore_calls:
        flush_pending_calls()

    if not seen_user:
        flush_head()

    return loaded
