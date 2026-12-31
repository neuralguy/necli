//! Event-owned CLI state; presentation accounting never mutates provider billing.
use super::{
    render_store::RenderStore,
    stream_blocks::{LatexConverter, Output},
    stream_projection::StreamProjection,
    subagent_read_model::{ChangeCallback, SubagentBuffer},
    subagent_renderer::tool_activity,
    subagent_view::{SharedBuffer, SubagentTracker},
    working_view::WorkingRound,
};
use crate::{
    application::{agent::context::SharedContext, sessions::service::SharedSession},
    core::{
        model_mapper::json_dumps,
        models::{
            agent::TokenUsage,
            agent_events::{RoundProgressEvent, SubagentProgressEvent},
            events::AgentEvent,
            primitives::JsonMap,
            usage::{cache_read_part, usage_parts},
        },
        ports::{diagnostics::DiagnosticSink, events::EventSink},
    },
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{collections::HashSet, sync::Arc};
pub type TrackedRun = (
    Arc<Mutex<SubagentTracker>>,
    Vec<SharedBuffer>,
    HashSet<(i64, i64)>,
);
#[doc(hidden)]
pub type LinkedToolOutput = Arc<
    dyn Fn(super::renderer_primitives::Lines, super::super::transcript_links::TranscriptLink)
        + Send
        + Sync,
>;
pub struct CliAgentProjection {
    pub render_store: RenderStore,
    pub diagnostics: Option<Arc<dyn DiagnosticSink>>,
    pub latex_converter: Option<LatexConverter>,
    pub static_capture: Option<Output>,
    pub block_capture: Option<Output>,
    #[doc(hidden)]
    pub tool_block_capture: Option<LinkedToolOutput>,
    pub replay_active: bool,
    pub welcome_capture: Option<String>,
    pub expanded_preview: bool,
    pub console_printed_any: bool,
    pub plan_panel: Option<super::plan_view::PlanPanel>,
    pub dynamic: IndexMap<String, Arc<dyn Fn() -> super::renderer_primitives::Lines + Send + Sync>>,
    pub context: Option<SharedContext>,
    pub session: Option<SharedSession>,
    pub routed_provider: Option<(Option<SharedSession>, String, String)>,
    pub refresh_status: Option<ChangeCallback>,
    pub refresh_activity: Option<ChangeCallback>,
    pub working: Option<WorkingRound>,
    pub continuation: Option<WorkingRound>,
    pub stream: StreamProjection,
    pub subagents: IndexMap<String, TrackedRun>,
    pub _archiving_subagents: IndexMap<String, Arc<Mutex<SubagentTracker>>>,
}
impl Default for CliAgentProjection {
    fn default() -> Self {
        Self::new(None, None)
    }
}
impl CliAgentProjection {
    pub fn new(
        render_store: Option<RenderStore>,
        diagnostics: Option<Arc<dyn DiagnosticSink>>,
    ) -> Self {
        Self {
            render_store: render_store.unwrap_or_default(),
            stream: StreamProjection::new(diagnostics.clone()),
            diagnostics,
            latex_converter: None,
            static_capture: None,
            block_capture: None,
            tool_block_capture: None,
            replay_active: false,
            welcome_capture: None,
            expanded_preview: false,
            console_printed_any: false,
            plan_panel: None,
            dynamic: IndexMap::new(),
            context: None,
            session: None,
            routed_provider: None,
            refresh_status: None,
            refresh_activity: None,
            working: None,
            continuation: None,
            subagents: IndexMap::new(),
            _archiving_subagents: IndexMap::new(),
        }
    }
    pub fn dynamic_lines(&self) -> super::renderer_primitives::Lines {
        let mut lines = self
            .dynamic
            .values()
            .flat_map(|render| render())
            .collect::<Vec<_>>();
        for (tracker, buffers, _) in self.subagents.values() {
            let tracker = tracker.lock();
            if !tracker.running {
                continue;
            }
            if tracker.phased {
                lines.push(ratatui::text::Line::raw(tracker.row_label()))
            } else {
                for buffer in buffers {
                    lines.push(ratatui::text::Line::raw(
                        tracker.agent_row_label(&buffer.lock()),
                    ));
                }
            }
        }
        if let Some(round) = self.working.as_ref().filter(|round| round.active) {
            lines.extend(round.render(false));
        }
        lines
    }
    pub fn bind_diagnostics(&mut self, diagnostics: Arc<dyn DiagnosticSink>) {
        self.diagnostics = Some(diagnostics.clone());
        self.stream.block_streamer.diagnostics = Some(diagnostics);
    }
    fn silent_console(&self) -> bool {
        self.context
            .as_ref()
            .and_then(|ctx| ctx.try_lock().map(|c| c.silent_console))
            .unwrap_or(false)
    }
    fn finish_round(&mut self, outcome: Option<&str>, error: &str) -> Result<(), String> {
        let silent = self.silent_console();
        let Some(working) = self.working.as_mut() else {
            return Ok(());
        };
        if let Some(session) = &self.session {
            if !working.worker_usage.is_empty() {
                let accounting = session.lock().accounting.clone();
                if working
                    .worker_usage
                    .keys()
                    .all(|model| accounting.pricing.known_pricing(model).is_some())
                {
                    working.subagent_cost = Some(accounting.subagent_cost(&working.worker_usage));
                }
            }
        }
        let Some(mut summary) = working.finish(outcome) else {
            return Ok(());
        };
        if !error.is_empty() {
            let error = crate::infrastructure::configuration::logger::_redact_sensitive_text(error);
            summary.insert("error".into(), error.into());
        }
        if !silent {
            if let Some(output) = self.block_capture.as_ref().or(self.static_capture.as_ref()) {
                let mut lines = working.render(true);
                lines.push(Default::default());
                output(lines);
            }
        }
        self.render_store.add("working", summary.clone())?;
        if let Some(session) = &self.session {
            let mut worked = JsonMap::new();
            for key in [
                "model",
                "elapsed",
                "ai_requests",
                "calls",
                "cache_read_tokens",
                "input_tokens",
                "output_tokens",
                "output_estimated",
                "outcome",
                "subagent_input_tokens",
                "subagent_output_tokens",
                "subagent_cache_read_tokens",
                "subagent_ai_requests",
                "subagent_calls",
                "cost",
                "subagent_cost",
            ] {
                worked.insert(key.into(), summary[key].clone());
            }
            if let Some(error) = summary.remove("error") {
                worked.insert("error".into(), error);
            }
            session
                .lock()
                .add_worked_message(&json_dumps(&Value::Object(worked), false), "")?;
        }
        Ok(())
    }
    fn apply_round(&mut self, event: &RoundProgressEvent) -> Result<(), String> {
        if event.kind == "model" && !event.router_id.is_empty() && !event.provider_id.is_empty() {
            let unchanged =
                self.routed_provider
                    .as_ref()
                    .is_some_and(|(prior, router, provider)| {
                        let same_session = match (prior.as_ref(), self.session.as_ref()) {
                            (Some(a), Some(b)) => Arc::ptr_eq(a, b),
                            (None, None) => true,
                            _ => false,
                        };
                        same_session && router == &event.router_id && provider == &event.provider_id
                    });
            if !unchanged {
                self.routed_provider = Some((
                    self.session.clone(),
                    event.router_id.clone(),
                    event.provider_id.clone(),
                ));
                if let Some(refresh) = &self.refresh_status {
                    refresh()
                }
            }
        }
        match event.kind.as_str() {
            "continue" => {
                if let Some(mut round) = self.continuation.take() {
                    round.context = self.context.clone();
                    round.refresh = self.refresh_activity.clone();
                    self.working = Some(round);
                }
            }
            "start" | "finish" => self.continuation = None,
            _ => {}
        }
        if matches!(event.kind.as_str(), "start" | "continue") {
            if let Some(working) = self.working.as_mut().filter(|r| r.active) {
                if event.kind == "continue" || (working.waiting && !self.subagents.is_empty()) {
                    let model = if self
                        .routed_provider
                        .as_ref()
                        .is_some_and(|(_, router, _)| router == &event.model)
                    {
                        ""
                    } else {
                        &event.model
                    };
                    working.begin_stream(model, event.index);
                    return Ok(());
                }
                self.finish_round(None, "")?;
            }
            let mut round = WorkingRound::new(&event.model, event.index);
            round.context = self.context.clone();
            round.refresh = self.refresh_activity.clone();
            round.invalidate();
            self.working = Some(round);
            return Ok(());
        }
        if event.kind == "finish"
            && event.outcome.as_deref() == Some("failed")
            && self.working.is_none()
        {
            let mut round = WorkingRound::new(&event.model, event.index);
            round.ai_requests = 0;
            self.working = Some(round);
        }
        let Some(round) = &mut self.working else {
            return Ok(());
        };
        match event.kind.as_str() {
            "model" => {
                round.model = event.model.clone();
                round.invalidate()
            }
            "finish" => self.finish_round(event.outcome.as_deref(), &event.error)?,
            "waiting" => round.mark_waiting(),
            "stream" => round.update_stream(&event.text, &event.call),
            "usage" => round.set_usage(event.usage.as_ref(), Some(event.index)),
            "calls" => round.observe_calls(&event.names),
            "call_started" => round.begin_call(&event.call, &event.detail),
            "call_finished" => round.finish_call(&event.call),
            "retry" => round.set_retry_status(event.attempt, event.total, Some(&event.error)),
            "retry_cleared" => round.clear_retry_status(),
            "subagent_usage" => round.add_subagent_usage(
                event.input_tokens,
                event.output_tokens,
                event.cache_read_tokens,
            ),
            "invalidate" => round.invalidate(),
            _ => {}
        }
        Ok(())
    }
    fn progress(&mut self, event: &SubagentProgressEvent) -> Result<(), String> {
        let (_, buffers, accounted) = self
            .subagents
            .get_mut(&event.run_id)
            .ok_or_else(|| format!("Unknown subagent run: {}", event.run_id))?;
        let mut buffer = buffers
            .get(event.index as usize)
            .ok_or("Unknown subagent worker index")?
            .lock();
        match event.kind.as_str() {
            "queued" => buffer.on_queued(),
            "started" | "resumed" => buffer.on_start(),
            "waiting" => buffer.on_waiting(),
            "chunk" => buffer.on_chunk(&event.text),
            "iteration" => {
                buffer.on_iteration(event.iteration);
                if let Some(round) = &mut self.working {
                    round.subagent_ai_requests += 1;
                    round.invalidate()
                }
            }
            "usage" if accounted.insert((event.index, event.iteration)) => {
                buffer.on_usage(event.usage.as_ref());
                let (input, output) = usage_parts(event.usage.as_ref());
                if let Some(round) = &mut self.working {
                    let cache = cache_read_part(event.usage.as_ref());
                    TokenUsage {
                        input_tokens: input,
                        output_tokens: output,
                        cache_read_tokens: cache,
                    }
                    .accumulate_for(&mut round.worker_usage, &buffer.model_label)?;
                    round.add_subagent_usage(input, output, cache)
                }
                drop(buffer);
                if let Some(refresh) = &self.refresh_status {
                    refresh()
                }
            }
            "tool_started" => {
                if let Some(round) = &mut self.working {
                    round.subagent_calls += 1;
                    round.invalidate()
                }
                let call = event.call.as_ref().ok_or("Missing subagent tool call")?;
                let (command, emoji) = tool_activity(call);
                buffer.on_tool_start(&call.tool_name, &command, Some(call.args.clone()));
                buffer.tool_events.last_mut().unwrap().emoji = emoji;
            }
            "tool_finished" => {
                let result = event
                    .result
                    .as_ref()
                    .ok_or("Missing subagent tool result")?;
                buffer.on_tool_done(
                    event.elapsed,
                    result.status == "error",
                    &result.output,
                    &result.effects,
                )
            }
            "done" => buffer.on_done(&event.text),
            "error" => buffer.on_error(&event.text),
            _ => {}
        }
        Ok(())
    }
    pub fn emit(&mut self, event: &AgentEvent) -> Result<(), String> {
        match event {
            AgentEvent::RoundProgressEvent(event) => return self.apply_round(event),
            AgentEvent::SubagentRunStarted(event) => {
                let mut buffers = vec![];
                for (i, task) in event.tasks.iter().enumerate() {
                    let mut b = SubagentBuffer::new(i as i64, task.prompt.clone());
                    b.model_label = event
                        .model_labels
                        .get(i)
                        .cloned()
                        .ok_or("Missing subagent model label")?;
                    b.preset = task.preset.clone().unwrap_or_default();
                    b.depends_on = task.depends_on.clone();
                    b.phase = task.phase.clone().unwrap_or_default();
                    b.label = task.label.clone().unwrap_or_default();
                    b.role = task.role.clone();
                    b.control = event.controls.get(i).cloned();
                    buffers.push(Arc::new(Mutex::new(b)));
                }
                let mut tracker = SubagentTracker::new(
                    buffers.clone(),
                    &event.name,
                    event.phased,
                    self.session.clone(),
                    self.diagnostics.clone(),
                    event.run_control.clone(),
                );
                tracker.refresh = self.refresh_activity.clone();
                tracker.start();
                self.subagents.insert(
                    event.run_id.clone(),
                    (Arc::new(Mutex::new(tracker)), buffers, HashSet::new()),
                );
            }
            AgentEvent::SubagentWorkerRegistered(event) => {
                let Some((tracker, buffers, _)) = self.subagents.get_mut(&event.run_id) else {
                    return Ok(());
                };
                if event.index != buffers.len() as i64 {
                    return Ok(());
                }
                let mut b = SubagentBuffer::new(event.index, event.prompt.clone());
                b.model_label = event.model_label.clone();
                b.role = event.role.clone();
                b.label = event.label.clone();
                b.phase = event.phase.clone();
                b.control = Some(event.control.clone());
                if let Some(task) = &event.task {
                    b.preset = task.preset.clone().unwrap_or_default();
                    b.depends_on = task.depends_on.clone();
                }
                let buffer = Arc::new(Mutex::new(b));
                tracker.lock().add_worker(buffer.clone());
                buffers.push(buffer);
            }
            AgentEvent::SubagentProgressEvent(event) => return self.progress(event),
            AgentEvent::SubagentRunFinished(event) => {
                let (tracker, buffers, _) = self
                    .subagents
                    .get_mut(&event.run_id)
                    .ok_or_else(|| format!("Unknown subagent run: {}", event.run_id))?;
                for result in &event.results {
                    let mut b = buffers
                        .get(result.task_index as usize)
                        .ok_or("Unknown subagent result index")?
                        .lock();
                    b.files_changed = result.files_changed.len() as i64;
                    if let Some(error) = result.error.as_ref().filter(|s| !s.is_empty()) {
                        b.on_error(error)
                    } else if !matches!(b.status.as_str(), "done" | "error") {
                        b.on_done(&result.response)
                    }
                }
                tracker.lock().stop(&event.run_id)?;
                if let Some(output) = self.static_capture.as_ref().filter(|_| {
                    !super::minimal::enabled(
                        super::super::configuration::legacy_read::current_ui_settings().as_ref(),
                    )
                }) {
                    output(tracker.lock().render_summary())
                }
                let (tracker, _, _) = self.subagents.shift_remove(&event.run_id).unwrap();
                if self.session.is_some() {
                    self._archiving_subagents
                        .insert(event.run_id.clone(), tracker);
                }
            }
            AgentEvent::SubagentRunArchiveCompleted(event) => {
                if let Some(tracker) = self
                    ._archiving_subagents
                    .shift_remove(&event.run_id)
                    .filter(|_| event.saved)
                {
                    tracker.lock().release_archived_buffers(&event.run_id)?;
                }
            }
            AgentEvent::StreamLifecycleEvent(_)
            | AgentEvent::StreamChunkReceived(_)
            | AgentEvent::NativeToolProgress(_) => {
                self.stream.silent_console = self.silent_console();
                self.stream.expanded_preview = self.expanded_preview;
                self.stream.block_streamer.latex_converter = self.latex_converter.clone();
                self.stream.block_streamer.output = self
                    .block_capture
                    .clone()
                    .or_else(|| self.static_capture.clone());
                // A provider can complete a whole block before any live
                // preview is drawn. Use the actual terminal width on that
                // path too, including the first response after a resize.
                if self.block_capture.is_some() {
                    self.stream.width = super::super::terminal::term_size().0.max(1) as usize;
                }
                self.stream.emit(event, &mut self.render_store)?;
                if let Some(refresh) = &self.refresh_activity {
                    refresh()
                }
            }
            AgentEvent::HistoryArchived(_) => self.stream._start(false),
            AgentEvent::StatusRefreshRequested(_) => {
                if let Some(refresh) = &self.refresh_status {
                    refresh()
                }
            }
            _ => {}
        }
        Ok(())
    }
}
#[derive(Clone)]
pub struct ProjectionEventSink {
    pub presenter: Arc<Mutex<super::presenter::RichAgentPresenter>>,
    pub projection: Arc<Mutex<CliAgentProjection>>,
    pub errors: Arc<Mutex<Vec<String>>>,
}
impl Default for ProjectionEventSink {
    fn default() -> Self {
        Self::new(CliAgentProjection::default())
    }
}
impl ProjectionEventSink {
    pub fn new(projection: CliAgentProjection) -> Self {
        Self {
            presenter: Arc::new(Mutex::new(super::presenter::RichAgentPresenter::new(true))),
            projection: Arc::new(Mutex::new(projection)),
            errors: Arc::default(),
        }
    }
}
impl EventSink for ProjectionEventSink {
    fn emit(&self, event: &AgentEvent) {
        self.emit_with_context(event, None)
    }
}
impl ProjectionEventSink {
    /// A run can own its sink. Retaining a strong reference back to that
    /// same run in the sink would keep the entire session alive after exit.
    pub fn emit_with_context(&self, event: &AgentEvent, context: Option<SharedContext>) {
        let mut projection = self.projection.lock();
        let temporary = context.is_some() && projection.context.is_none();
        if temporary {
            if let Some(round) = projection.working.as_mut() {
                round.context = context.clone()
            }
            projection.context = context;
        }
        let result = super::projection_context::use_cli_projection(self.projection.clone(), || {
            self.presenter.lock().emit(&mut projection, event)
        });
        if temporary {
            projection.context = None;
            if let Some(round) = projection.working.as_mut() {
                round.context = None
            }
        }
        if let Err(error) = result {
            let diagnostics = projection.diagnostics.clone();
            drop(projection);
            if let Some(sink) = diagnostics {
                sink.record(
                    "error",
                    "ui.projection_failed",
                    "Failed to update CLI projection",
                    json!({"error":error}).as_object().unwrap(),
                );
            }
            self.errors.lock().push(error);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::infrastructure::tools::runtime::background::monotonic;

    #[test]
    fn waiting_metrics_and_timer_apply_only_to_a_continuation() {
        let sink = ProjectionEventSink::default();
        let round = |kind: &str| {
            RoundProgressEvent {
                kind: kind.into(),
                model: "fixture".into(),
                ..Default::default()
            }
            .into()
        };
        let before = monotonic();
        let inherited = before - 10.;
        let waiting = || {
            let mut working = WorkingRound::new("fixture", 0);
            working.started_at = inherited;
            working.subagent_ai_requests = 2;
            working.subagent_calls = 1;
            working.add_subagent_usage(20, 30, 10);
            working.mark_waiting();
            working
        };
        sink.projection.lock().continuation = Some(waiting());
        sink.emit_with_context(&round("continue"), None);
        {
            let projection = sink.projection.lock();
            let working = projection.working.as_ref().unwrap();
            assert_eq!(working.started_at, inherited);
            assert!(working.elapsed() >= 10.);
            assert_eq!(working.ai_requests, 2);
            assert_eq!(working.subagent_ai_requests, 2);
            assert_eq!(working.subagent_calls, 1);
            assert_eq!(working.subagent_input_tokens, 20);
            assert_eq!(working.subagent_output_tokens, 30);
            assert_eq!(working.subagent_cache_read_tokens, 10);
        }
        sink.projection.lock().continuation = Some(waiting());
        sink.emit_with_context(&round("start"), None);
        let projection = sink.projection.lock();
        let working = projection.working.as_ref().unwrap();
        assert!(working.started_at >= before);
        assert_eq!(working.render(false).len(), 2);
        assert!(projection.continuation.is_none());
    }
}
