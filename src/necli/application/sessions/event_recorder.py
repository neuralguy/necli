from __future__ import annotations

import time
from collections.abc import Callable
from copy import deepcopy

from necli.application.sessions.session import Session
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.events import AgentEvent, BackgroundJobEvent
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.models.usage import cache_read_part, usage_parts


class TypedEventRecorder:
    """Record ordered events and persist background and subagent tool activity"""

    def __init__(self, *, session: Session | None = None, save_session: Callable | None = None) -> None:
        """Initialize the recorder with optional session persistence"""
        self._events: list[AgentEvent] = []
        self._session = session
        self._save_session = save_session

    def emit(self, *, event: AgentEvent) -> None:
        """Record one event and persist completed background or live subagent activity"""
        self._events.append(event)

        if self._session is None:
            return

        if isinstance(event, BackgroundJobEvent):
            job = event.job

            if event.kind != "updated" or job.status == "running" or job.delivered or not job.deliver_result:
                return

            if job.status == "done":
                status = "ok"
            else:
                status = "error"

            self._session.add_background_result(
                call=ToolCall(
                    id=job.source_tool_call_id, command=job.command, tool_name="shell",
                    args={"command": job.command, "background": True},
                ),
                result=ToolResult(
                    name="shell", status=status, output=job.output,
                    command=job.command, exit_code=job.exit_code,
                    elapsed=max(0.0, job.finished_at - job.started_at),
                    source_call_id=job.source_tool_call_id,
                ),
            )

            if self._save_session is not None:
                self._save_session(session=self._session)

            return

        if not isinstance(event, SubagentProgressEvent):
            return

        if event.kind not in {"usage", "tool_started", "tool_finished"}:
            return

        worker = next(
            (worker for worker in self._session.subagent_activity
             if worker["run_id"] == event.run_id and worker["index"] == event.index),
            None,
        )

        if worker is None:
            worker = {
                "run_id": event.run_id,
                "index": event.index,
                "model": event.model_label,
                "input_tokens": 0,
                "cache_read_tokens": 0,
                "output_tokens": 0,
                "calls": [],
            }
            self._session.subagent_activity.append(worker)

        if event.model_label:
            worker["model"] = event.model_label

        if event.kind == "usage":
            input_tokens, output_tokens = usage_parts(usage=event.usage)
            worker["input_tokens"] += input_tokens
            worker["cache_read_tokens"] = worker.get("cache_read_tokens", 0) + cache_read_part(usage=event.usage)
            worker["output_tokens"] += output_tokens
        elif event.kind == "tool_started":
            worker["calls"].append({
                "id": event.call.id,
                "name": event.call.tool_name,
                "args": deepcopy(x=event.call.args),
                "started_at": time.time(),
                "finished_at": None,
                "result": None,
            })
        else:
            call = next(
                call for call in reversed(worker["calls"])
                if call["id"] == event.call.id and call["finished_at"] is None
            )
            call["finished_at"] = time.time()
            call["completion_order"] = sum(
                activity["finished_at"] is not None
                for recorded_worker in self._session.subagent_activity
                for activity in recorded_worker["calls"]
            )
            call["result"] = event.result.to_dict()

        if self._save_session is not None:
            self._save_session(session=self._session)

    @property
    def events(self) -> tuple[AgentEvent, ...]:
        """Expose an immutable snapshot of the event collection"""
        return tuple(self._events)
