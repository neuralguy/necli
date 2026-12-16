from dataclasses import dataclass
from pathlib import Path

from necli.application.sessions.session import Session
from necli.application.sessions.transcript import (
    deserialize_tool_result,
    message_tool_calls,
    pair_tool_results,
    parse_tool_results,
)
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolExecutionRecord, ToolResult
from necli.core.models.usage import cache_read_part, usage_parts
from necli.interfaces.shared.localization import Localization
from necli.interfaces.shared.session_history import completed_tasks
from necli.interfaces.telegram.event_mirror import (
    format_task_status,
    task_status_header,
    task_tool_entry,
)
from necli.interfaces.telegram.rich_format import Answer


@dataclass(frozen=True, slots=True)
class ArchivedTask:
    """Retain both card layouts and the tool results available for replay"""

    standard_summary: str
    rich_summary: str
    tools: list[tuple[ToolCall, ToolResult]]
    answer: Answer
    session_id: str
    has_log: bool


def _archived_task(
    *, prompt: Message, messages: list[Message], answer: str, directory: Path, localization: Localization, session_id: str,
) -> ArchivedTask:
    """Recover the task card and tool results without running any historical calls"""
    requests = input_tokens = cache_tokens = output_tokens = 0
    tools = []
    pending_calls: list[ToolCall] = []
    completion_saved = False
    agent_messages: dict[int, list[str]] = {}
    intermediate_text = ""

    for message in messages:
        if message.role == "assistant":
            requests += 1
            intermediate_text = message.content.strip()

            if message.intermediate:
                if intermediate_text:
                    agent_messages.setdefault(len(tools), []).append(intermediate_text)

                intermediate_text = ""

            if completion_saved:
                completion_saved = False
                continue

            incoming, outgoing = usage_parts(usage=message.usage)
            input_tokens += incoming
            output_tokens += outgoing
            cache_tokens += cache_read_part(usage=message.usage)
        elif message.role == "tool_call":
            calls = message_tool_calls(message=message)

            if intermediate_text and any(call.tool_name != "finish" for call in calls):
                agent_messages.setdefault(len(tools), []).append(intermediate_text)
                intermediate_text = ""

            pending_calls.extend(calls)
        elif message.role == "tool_result":
            if message.tool_results:
                pairs = []

                for stored in message.tool_results:
                    if "execution_record" in stored:
                        record = ToolExecutionRecord.from_dict(data=stored["execution_record"])
                        pairs.append((record.call, record.result))
                        pending_calls[:] = [pending for pending in pending_calls if pending.id != record.call.id]
                    else:
                        pairs.extend(pair_tool_results(pending_calls=pending_calls, results=[deserialize_tool_result(d=stored)]))
            else:
                pairs = pair_tool_results(pending_calls=pending_calls, results=parse_tool_results(text=message.content))

            for call, result in pairs:
                if result.name == "finish" and result.status == "ok" and result.output:
                    completion_saved = True

                if result.name not in ("finish", "compress_history"):
                    tools.append((call, result))

    history = [task_tool_entry(call=call, result=result, localization=localization) for call, result in tools]
    summaries = []
    saved_standard = None

    for rich in (False, True):
        path = task_preview_path(directory=directory, message_id=prompt.id, rich=rich)

        try:
            summary = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            summary = format_task_status(
                header=task_status_header(text=prompt.content), requests=requests, tool_count=len(history),
                input_tokens=input_tokens, cache_tokens=cache_tokens, output_tokens=output_tokens, history=history,
                localization=localization, rich=rich, agent_messages=agent_messages,
            )

            if rich and saved_standard is not None:
                saved = saved_standard.split("\n\n", 3)

                if len(history) > 20:
                    summary = "\n\n".join(saved[:2] + summary.split("\n\n", 2)[2:] + saved[3:])
                else:
                    summary = saved_standard
        else:
            summary = summary.replace("📨 <i>task — ", "📨 <i>", 1)
            header, gap, body = summary.partition("\n\n")
            counters, divider, tail = body.partition("\n\n")
            lines = counters.splitlines()

            if len(lines) in (2, 3):
                requests_value = lines[0].partition(":</b> ")[2]
                tokens_value = lines[-1].partition(":</b> ")[2]

                if requests_value.isdecimal() and tokens_value:
                    counters = (
                        f"<b>{localization.t(key='tgm.st_requests')}:</b> {requests_value}\n"
                        f"<b>{localization.t(key='tgm.st_calls')}:</b> {len(history)}\n"
                        f"<b>{localization.t(key='tgm.st_tokens')}:</b> {tokens_value}"
                    )
                    summary = f"{header}{gap}{counters}{divider}{tail}"

            if not rich:
                saved_standard = summary

        summaries.append(summary)

    return ArchivedTask(
        standard_summary=summaries[0], rich_summary=summaries[1], tools=tools, answer=Answer(text=answer.strip()),
        session_id=session_id, has_log=bool(tools or agent_messages),
    )


def task_preview_path(*, directory: Path, message_id: str, rich: bool = False) -> Path:
    """Locate the archived card in the requested message format"""
    extension = "html"

    if rich:
        extension = "rich.html"

    return directory / "telegram_task_previews" / f"{message_id.encode().hex()}.{extension}"


def session_history(*, session: Session, directory: Path, localization: Localization) -> list[ArchivedTask]:
    """Return the five most recent completed tasks in chronological order"""
    return [
        _archived_task(prompt=prompt, messages=messages, answer=answer, directory=directory, localization=localization, session_id=session.id)
        for prompt, messages, answer in completed_tasks(session=session, limit=5)
    ]
