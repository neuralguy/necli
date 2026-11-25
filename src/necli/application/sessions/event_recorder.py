from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from copy import deepcopy

from necli.application.sessions.session import Session
from necli.application.sessions.transcript import serialize_tool_result
from necli.core.models.agent_events import (
    HistoryArchived,
    ModelResponseReceived,
    StreamChunkReceived,
    StreamLifecycleEvent,
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
    ToolCheckpoint,
)
from necli.core.models.events import AgentEvent, BackgroundJobEvent
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.models.usage import cache_read_part, usage_parts


class TypedEventRecorder:
    """Persist execution boundaries and bounded live response checkpoints"""

    def __init__(self, *, session: Session | None = None, save_session: Callable | None = None, append_event: Callable | None = None) -> None:
        """Initialize the recorder with optional session persistence"""
        self._session = session
        self._save_session = save_session
        self._append_event = append_event
        self._text = ""
        self._reasoning = ""
        self._model = ""
        self._last_stream_save = 0.0
        self._response_id = uuid.uuid4().hex
        self._response_completed = False
        self._worker_models: dict[str, list[str]] = {}

    def replace_session(self, *, session: Session) -> None:
        """Retarget persistence when the run activates another conversation"""
        self._session = session
        self._text = ""
        self._reasoning = ""
        self._worker_models.clear()

    def emit(self, *, event: AgentEvent) -> None:
        """Journal current activity before forwarding execution to the next boundary"""
        if self._session is None:
            return

        if isinstance(event, HistoryArchived):
            self._text = ""
            self._reasoning = ""
            return

        if self._append_event is not None:
            if isinstance(event, StreamLifecycleEvent) and event.kind == "started":
                self._model = event.model
                self._text = ""
                self._reasoning = ""
                self._last_stream_save = time.monotonic()
                self._response_id = uuid.uuid4().hex
                self._response_completed = False
            elif isinstance(event, (StreamChunkReceived, ModelResponseReceived)):
                if isinstance(event, ModelResponseReceived) and event.recorded:
                    return

                if isinstance(event, ModelResponseReceived):
                    self._text = event.text
                    self._reasoning = event.reasoning
                elif event.kind in {"text", "finish"}:
                    self._text = event.text
                elif event.kind == "reasoning":
                    self._reasoning = event.text

                now = time.monotonic()

                if isinstance(event, ModelResponseReceived) or (not self._response_completed and now - self._last_stream_save >= 10):
                    record = {"kind": "stream", "id": self._response_id, "text": self._text, "reasoning": self._reasoning, "model": self._model, "timestamp": time.time()}

                    if isinstance(event, ModelResponseReceived) and not event.cancelled:
                        self._response_completed = True
                        record["kind"] = "response"
                        record["calls"] = list(event.calls)
                        input_tokens, output_tokens = usage_parts(usage=event.usage)
                        record["usage"] = {"input": input_tokens, "output": output_tokens, "cache_read": cache_read_part(usage=event.usage)}

                    self._append_event(session=self._session, event=record)
                    self._last_stream_save = now

            elif isinstance(event, ToolCheckpoint):
                record = {"kind": "tool_started", "call": {"id": event.call.id, "name": event.call.tool_name, "args": event.call.args}, "timestamp": time.time()}

                if event.result is not None:
                    record["kind"] = "tool_finished"
                    record["result"] = serialize_tool_result(result=event.result)
                    record["result"]["source_call_id"] = event.call.id

                if event.result is None and not self._response_completed and (self._text or self._reasoning):
                    self._append_event(session=self._session, event={"kind": "stream", "id": self._response_id, "text": self._text, "reasoning": self._reasoning, "model": self._model, "timestamp": time.time()})

                self._append_event(session=self._session, event=record)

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

        if isinstance(event, SubagentRunStarted):
            self._worker_models[event.run_id] = list(event.model_labels)
            return

        if isinstance(event, SubagentWorkerRegistered):
            self._worker_models[event.run_id].append(event.model_label)
            return

        if isinstance(event, SubagentRunFinished):
            self._worker_models.pop(event.run_id, None)

            for worker in self._session.subagent_activity:
                if worker["run_id"] == event.run_id:
                    worker["finished"] = True

            if self._save_session is not None:
                self._save_session(session=self._session)

            return

        if not isinstance(event, SubagentProgressEvent):
            return

        if event.kind not in {"usage", "tool_started", "tool_finished"}:
            return

        record = {"kind": f"subagent_{event.kind}", "run_id": event.run_id, "index": event.index, "model": event.model_label}

        if event.kind == "usage":
            worker = next((worker for worker in self._session.subagent_activity if worker["run_id"] == event.run_id and worker["index"] == event.index), {})

            if event.iteration <= dict.get(worker, "usage_sequence", -1):
                return

            if not record["model"]:
                models = self._worker_models.get(event.run_id)

                if models is not None:
                    record["model"] = models[event.index]
                else:
                    record["model"] = worker.get("model", "")

            input_tokens, output_tokens = usage_parts(usage=event.usage)
            record.update(
                usage={"input_tokens": input_tokens, "output_tokens": output_tokens, "cache_read_tokens": cache_read_part(usage=event.usage)},
                timestamp=time.time(), iteration=event.iteration,
            )
        elif event.kind == "tool_started":
            record["call"] = {
                "id": event.call.id,
                "name": event.call.tool_name,
                "args": deepcopy(x=event.call.args),
                "started_at": time.time(),
                "finished_at": None,
                "result": None,
            }
        else:
            worker = next(worker for worker in self._session.subagent_activity if worker["run_id"] == event.run_id and worker["index"] == event.index)
            calls = worker["calls"]
            record["call_index"] = next(index for index in range(len(calls) - 1, -1, -1) if calls[index]["id"] == event.call.id and calls[index]["finished_at"] is None)
            record["finished_at"] = time.time()
            record["completion_order"] = sum(dict.get(worker, "completed_calls", 0) for worker in self._session.subagent_activity)
            record["result"] = serialize_tool_result(result=event.result)

        if self._append_event is None:
            self._session.apply_subagent_progress(event=record)
        else:
            self._append_event(session=self._session, event=record)
