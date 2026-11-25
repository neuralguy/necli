from pathlib import Path

from necli.application.sessions.session import Session
from necli.application.sessions.transcript import (
    deserialize_tool_result,
    message_tool_calls,
    pair_tool_results,
    parse_tool_results,
)
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolExecutionRecord
from necli.core.models.usage import cache_read_part, usage_parts
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.event_mirror import (
    format_assistant,
    format_task_status,
    task_status_header,
    task_tool_entry,
)
from necli.interfaces.telegram.view_helpers import escape_html


def _task_preview(*, task: str, messages: list[Message], localization: Localization) -> str:
    """Rebuild task status in the order that recorded requests and tools finished"""
    requests = input_tokens = cache_tokens = output_tokens = 0
    history = []
    pending_calls: list[ToolCall] = []
    completion_saved = False

    for message in reversed(messages):
        if message.role == "assistant":
            requests += 1

            if completion_saved:
                completion_saved = False
                continue

            incoming, outgoing = usage_parts(usage=message.usage)
            input_tokens += incoming
            output_tokens += outgoing
            cache_tokens += cache_read_part(usage=message.usage)
        elif message.role == "tool_call":
            pending_calls.extend(message_tool_calls(message=message))
        elif message.role == "tool_result":
            if not message.tool_results:
                pairs = pair_tool_results(pending_calls=pending_calls, results=parse_tool_results(text=message.content))
                history.extend(task_tool_entry(call=call, result=result) for call, result in pairs)
                continue

            for stored in message.tool_results:
                if "execution_record" in stored:
                    record = ToolExecutionRecord.from_dict(data=stored["execution_record"])
                    call, result = record.call, record.result
                    pending_calls[:] = [pending for pending in pending_calls if pending.id != call.id]
                else:
                    result = deserialize_tool_result(d=stored)
                    (call, result), = pair_tool_results(pending_calls=pending_calls, results=[result])

                if result.name == "finish" and result.status == "ok" and result.output:
                    completion_saved = True

                if result.name not in ("finish", "compress_history"):
                    history.append(task_tool_entry(call=call, result=result))

    return format_task_status(
        header=task_status_header(text=task), requests=requests, input_tokens=input_tokens,
        cache_tokens=cache_tokens, output_tokens=output_tokens, history=history, localization=localization,
    )


def task_preview_path(*, directory: Path, message_id: str) -> Path:
    """Locate the saved live preview by its archived user message identifier"""
    return directory / "telegram_task_previews" / f"{message_id.encode().hex()}.html"


def session_history(*, session: Session, directory: Path, settings: SettingsPort, localization: Localization) -> list[tuple[str, str]]:
    """Render the five most recent task previews and final answers in chronological order"""
    pairs = []
    messages = []
    answer = ""
    passed_tool_call = False

    for message in reversed(session.messages):
        if message.role == "tool_call":
            passed_tool_call = True
        elif message.role == "assistant" and not answer and not passed_tool_call and not message.tool_calls:
            answer = message.content.strip()
        elif message.role == "user" and not message.synthetic:
            if answer:
                path = task_preview_path(directory=directory, message_id=message.id)

                try:
                    preview = path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    preview = _task_preview(task=message.content, messages=messages, localization=localization)
                rendered = format_assistant(text=answer, cancelled=False, settings=settings)
                pairs.append((preview, rendered or escape_html(value=answer)))

                if len(pairs) == 5:
                    break

            answer = ""
            passed_tool_call = False
            messages.clear()
            continue

        messages.append(message)

    pairs.reverse()
    return pairs
