from necli.core.models.agent_events import (
    RoundProgressEvent,
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
)
from necli.core.models.usage import cache_read_part, usage_parts
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.stream_projection import StreamProjection
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import tool_activity
from necli.interfaces.cli.ui.agent.subagent_view import SubagentTracker
from necli.interfaces.cli.ui.agent.working_view import WorkingRound


class CliAgentProjection:
    """Own CLI presentation state and apply progress events"""

    def __init__(self, render_store: RenderStore | None = None, *, diagnostics: DiagnosticSink | None = None) -> None:
        """Initialize the CLI presentation state"""
        if render_store is None:
            self.render_store = RenderStore()
        else:
            self.render_store = render_store
        self.diagnostics = diagnostics
        self.latex_converter = None
        self.static_capture = None
        self.replay_active = False
        self.welcome_capture: str | None = None
        self.expanded_preview = False
        self.console_printed_any = False
        self.plan_panel = None
        self.context = None
        self.session = None
        self.routed_provider: tuple[object, str, str] | None = None
        self.refresh_status = None
        self.refresh_activity = None
        self.working = None
        self.stream = StreamProjection(projection=self)
        self.subagents = {}
        self._archiving_subagents: dict[str, SubagentTracker] = {}

    def bind_diagnostics(self, *, diagnostics: DiagnosticSink) -> None:
        """Bind the composed run sink to the current projection and its streamer."""
        self.diagnostics = diagnostics
        self.stream.block_streamer.diagnostics = diagnostics

    def emit(self, event) -> None:
        """Apply round-progress and subagent events to CLI presentation state"""
        if isinstance(event, RoundProgressEvent):
            if event.kind == "model" and event.router_id and event.provider_id:
                routed_provider = (self.session, event.router_id, event.provider_id)

                if self.routed_provider != routed_provider:
                    self.routed_provider = routed_provider

                    if self.refresh_status is not None:
                        self.refresh_status()

            if event.kind in {"start", "continue"}:
                if self.working is None or not self.working.active:
                    self.working = WorkingRound(projection=self, model=event.model, index=event.index)
                elif event.kind == "start":
                    self.working.finish()
                    self.working = WorkingRound(projection=self, model=event.model, index=event.index)
                else:
                    self.working.begin_stream(index=event.index)
            elif self.working is not None:
                if event.kind == "model":
                    self.working.model = event.model
                    self.working.invalidate()
                elif event.kind == "finish":
                    self.working.finish(outcome=event.outcome)
                elif event.kind == "waiting":
                    self.working.mark_waiting()
                elif event.kind == "stream":
                    self.working.update_stream(text=event.text, current_call=event.call)
                elif event.kind == "usage":
                    self.working.set_usage(event.usage, stream_index=event.index)
                elif event.kind == "calls":
                    self.working.observe_calls(names=list(event.names))
                elif event.kind == "call_started":
                    self.working.begin_call(name=event.call, detail=event.detail)
                elif event.kind == "call_finished":
                    self.working.finish_call(name=event.call)
                elif event.kind == "retry":
                    self.working.set_retry_status(attempt=event.attempt, total=event.total, error=event.error)
                elif event.kind == "retry_cleared":
                    self.working.clear_retry_status()
                elif event.kind == "subagent_usage":
                    self.working.add_subagent_usage(input_tokens=event.input_tokens, output_tokens=event.output_tokens, cache_read_tokens=event.cache_read_tokens)
                elif event.kind == "invalidate":
                    self.working.invalidate()
            return

        if isinstance(event, SubagentRunStarted):
            buffers = [
                SubagentBuffer(
                    index=index,
                    prompt=task.prompt or "",
                    model_label=event.model_labels[index],
                    preset=task.preset or "",
                    depends_on=task.depends_on or [],
                    phase=task.phase or "",
                    label=task.label or "",
                    role=task.role or "",
                    control=event.controls[index],
                )
                for index, task in enumerate(event.tasks)
            ]
            tracker = SubagentTracker(buffers=buffers, name=event.name, phased=event.phased, session=self.session, diagnostics=self.diagnostics, run_control=event.run_control)
            tracker.start()
            self.subagents[event.run_id] = (tracker, buffers, set())
            return

        if isinstance(event, SubagentWorkerRegistered):
            run = self.subagents.get(event.run_id)
            if run is None:
                return
            tracker, buffers, _ = run
            if event.index != len(buffers):
                return
            buffer = SubagentBuffer(
                index=event.index, prompt=event.prompt, model_label=event.model_label,
                role=event.role, label=event.label, phase=event.phase, control=event.control,
            )
            if event.task is not None:
                buffer.preset = event.task.preset or ""
                buffer.depends_on = event.task.depends_on
            tracker.add_worker(buffer=buffer)
            return

        if isinstance(event, SubagentProgressEvent):
            tracker, buffers, accounted = self.subagents[event.run_id]
            buffer = buffers[event.index]
            if event.kind == "queued":
                buffer.on_queued()
            elif event.kind in {"started", "resumed"}:
                buffer.on_start()
            elif event.kind == "waiting":
                buffer.on_waiting()
            elif event.kind == "chunk":
                buffer.on_chunk(text=event.text)
            elif event.kind == "iteration":
                buffer.on_iteration(n=event.iteration)

                if self.working is not None:
                    self.working.subagent_ai_requests += 1
                    self.working.invalidate()

            elif event.kind == "usage" and (event.index, event.iteration) not in accounted:
                accounted.add((event.index, event.iteration))
                buffer.on_usage(usage_metadata=event.usage)
                input_tokens, output_tokens = usage_parts(usage=event.usage)
                cache_read_tokens = cache_read_part(usage=event.usage)

                if self.working is not None:
                    self.working.add_subagent_usage(input_tokens=input_tokens, output_tokens=output_tokens, cache_read_tokens=cache_read_tokens)

                if self.refresh_status is not None:
                    self.refresh_status()
            elif event.kind == "tool_started":
                if self.working is not None:
                    self.working.subagent_calls += 1
                    self.working.invalidate()

                command, emoji = tool_activity(call=event.call)
                buffer.on_tool_start(tool_name=event.call.tool_name, command=command, args=event.call.args)
                buffer.tool_events[-1].emoji = emoji
            elif event.kind == "tool_finished":
                buffer.on_tool_done(elapsed=event.elapsed, error=event.result.status == "error", output=event.result.output, effects=event.result.effects)
            elif event.kind == "done":
                buffer.on_done(response=event.text)
            elif event.kind == "error":
                buffer.on_error(error=event.text)
            return

        if isinstance(event, SubagentRunFinished):
            tracker, buffers, _ = self.subagents[event.run_id]
            for result in event.results:
                buffer = buffers[result.task_index]
                buffer.files_changed = len(result.files_changed)
                if result.error:
                    buffer.on_error(error=result.error)
                elif buffer.status not in {"done", "error"}:
                    buffer.on_done(response=result.response)
            tracker.stop(run_id=event.run_id)
            del self.subagents[event.run_id]

            if self.session is not None:
                self._archiving_subagents[event.run_id] = tracker

        if isinstance(event, SubagentRunArchiveCompleted):
            tracker = self._archiving_subagents.pop(event.run_id, None)

            if tracker is not None and event.saved:
                tracker.release_archived_buffers(run_id=event.run_id)
