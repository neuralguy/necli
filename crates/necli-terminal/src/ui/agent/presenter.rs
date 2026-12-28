//! Route typed model, tool, status and background events to one CLI projection.
use super::{
    super::{
        configuration::i18n::{format_duration, t},
        mascot_hooks::SharedMascotHooks,
    },
    background_view::{
        attach_background_job, detach_background_job, update_background_job,
        update_background_progress, Processes, Views,
    },
    plan_view::handle_plan_update,
    projection::CliAgentProjection,
    subagent_display::{show_subagent_done, show_subagent_start, show_subagent_status},
    tool_view::{
        _w, print_block, print_static, render_scan_combined, show_command, show_plan_update,
        show_scan_combined, show_tool_combined,
    },
    working_view::{cfg, strong, style},
};
use crate::{
    core::{
        models::{
            agent_events::{AgentNotice, RoundProgressEvent, StatusChanged, ToolFinished},
            events::AgentEvent,
            tools::{ToolCall, ToolResult},
        },
        ports::background::BackgroundProcessControl,
    },
    infrastructure::tools::runtime::background::monotonic,
};
use ratatui::{
    style::Modifier,
    text::{Line, Span},
};
use serde_json::Value;
use std::sync::Arc;

/// Poll answers are notice panels. Subagent panels use different border
/// glyphs, horizontal padding and clipping rules, even in the default theme.
fn poll_answer_panel(rows: Vec<Line<'static>>, width: usize) -> Vec<Line<'static>> {
    use super::super::{configuration::legacy_read::ui_for_render, text_layout::rich_wrapped_line};
    let width = width.max(3);
    let padding = ui_for_render().get("paddings.notice", serde_json::json!([0, 1]));
    let pad = |i: usize, default: usize| {
        padding
            .get(i)
            .and_then(Value::as_u64)
            .unwrap_or(default as u64)
            .min(width as u64) as usize
    };
    let top = pad(0, 0);
    let right = pad(1, 1).min((width - 3) / 2);
    let bottom = pad(2, top);
    let left = pad(3, right).min(width - 3 - right);
    let inner = width - 2 - left - right;
    let (a, b, c, d, h, v) = match cfg("borders.notice").as_str() {
        "SQUARE" | "SQUARE_DOUBLE_HEAD" => ("┌", "┐", "└", "┘", "─", "│"),
        "DOUBLE" => ("╔", "╗", "╚", "╝", "═", "║"),
        "HEAVY" | "HEAVY_HEAD" => ("┏", "┓", "┗", "┛", "━", "┃"),
        "ASCII" => ("+", "+", "+", "+", "-", "|"),
        _ => ("╭", "╮", "╰", "╯", "─", "│"),
    };
    let border = style("accent");
    let rule = h.repeat(width - 2);
    let mut result = vec![Line::styled(format!("{a}{rule}{b}"), border)];
    let content = rows.iter().flat_map(|line| rich_wrapped_line(line, inner));
    let blank = |n| std::iter::repeat_with(Line::default).take(n);
    for line in blank(top).chain(content).chain(blank(bottom)) {
        let trailing = right + inner.saturating_sub(line.width());
        let mut spans = vec![Span::styled(v, border), Span::raw(" ".repeat(left))];
        spans.extend(line.spans);
        spans.push(Span::raw(" ".repeat(trailing)));
        spans.push(Span::styled(v, border));
        result.push(Line::from(spans));
    }
    result.push(Line::styled(format!("{c}{rule}{d}"), border));
    result
}

#[derive(Default)]
pub struct RichAgentPresenter {
    pub processes: Option<Processes>,
    pub mascot_hooks: Option<SharedMascotHooks>,
    pub views: Views,
    pub(crate) minimal: Option<super::minimal::Summary>,
    pub scan_pairs: Option<Vec<ToolFinished>>,
    pub scan_batch: bool,
    pub streaming_tools: bool,
    pub tool_shell: bool,
    /// Use static plan output when no interactive terminal is attached.
    pub live: bool,
}
fn scan(call: &ToolCall) -> bool {
    matches!(call.tool_name.as_str(), "read" | "grep")
}
impl RichAgentPresenter {
    pub fn new(live: bool) -> Self {
        Self {
            live,
            ..Self::default()
        }
    }
    pub fn bind_processes(&mut self, processes: &Arc<dyn BackgroundProcessControl>) {
        self.processes = Some(Arc::downgrade(processes))
    }
    pub fn emit(
        &mut self,
        projection: &mut CliAgentProjection,
        event: &AgentEvent,
    ) -> Result<(), String> {
        if let Some(summary) = &mut self.minimal {
            let boundary = match event {
                AgentEvent::ToolFinished(e) => {
                    super::tool_view::_store_tool(
                        projection,
                        &e.call,
                        Some(&e.result),
                        &e.subtitle,
                    )?;
                    summary.add(
                        &e.call.tool_name,
                        e.call.args.get("path").and_then(Value::as_str),
                        &e.result.status,
                    );
                    if let Some(hooks) = &self.mascot_hooks {
                        hooks.lock().notify_tool_result(&e.result);
                    }
                    false
                }
                AgentEvent::ToolCommandReceived(e) => {
                    super::tool_view::_store_tool(projection, &e.call, None, &e.subtitle)?;
                    summary.add(&e.call.tool_name, None, "skipped");
                    false
                }
                AgentEvent::PlanUpdated(_)
                | AgentEvent::SubagentStarted(_)
                | AgentEvent::SubagentStatusChanged(_)
                | AgentEvent::SubagentFinished(_)
                | AgentEvent::ToolStarted(_)
                | AgentEvent::ToolBatchStarted(_)
                | AgentEvent::ToolBatchFinished(_)
                | AgentEvent::NativeToolProgress(_) => return Ok(()),
                AgentEvent::StreamChunkReceived(e) => {
                    !e.text.trim().is_empty()
                        && match e.kind.as_str() {
                            "text" | "tool_prefix" => e.text != projection.stream.text,
                            "reasoning" => e.text != projection.stream.reasoning,
                            "finish" => true,
                            _ => false,
                        }
                }
                AgentEvent::StreamLifecycleEvent(e) => match e.kind.as_str() {
                    "completed" => !e.text.trim().is_empty(),
                    "finished" => {
                        e.cancelled
                            || (!e.text.trim().is_empty() && e.text != projection.stream.text)
                    }
                    _ => false,
                },
                AgentEvent::RoundProgressEvent(e) => {
                    matches!(e.kind.as_str(), "finish" | "start" | "waiting")
                }
                AgentEvent::StatusChanged(_)
                | AgentEvent::AgentNotice(_)
                | AgentEvent::HistoryArchived(_) => true,
                _ => false,
            };
            if matches!(
                event,
                AgentEvent::ToolFinished(_) | AgentEvent::ToolCommandReceived(_)
            ) {
                let rows = summary.rows();
                projection
                    .dynamic
                    .insert("minimal".into(), Arc::new(move || rows.clone()));
                return Ok(());
            }
            if boundary && projection.dynamic.shift_remove("minimal").is_some() {
                let rows = std::mem::take(summary).rows();
                if !rows.is_empty() {
                    print_block(projection, rows);
                }
            }
        }
        match event {
            AgentEvent::StreamLifecycleEvent(e) => match e.kind.as_str() {
                "started" | "preview_reset" => {
                    self.flush_stream_scans(projection)?;
                    self.streaming_tools = true
                }
                "finished" | "completed" => {
                    self.flush_stream_scans(projection)?;
                    self.streaming_tools = false
                }
                _ => {}
            },
            AgentEvent::ToolStarted(e) if !scan(&e.call) => self.flush_stream_scans(projection)?,
            AgentEvent::ToolFinished(e) if !scan(&e.call) => self.flush_stream_scans(projection)?,
            AgentEvent::StreamChunkReceived(e) if matches!(e.kind.as_str(), "text" | "finish") => {
                self.flush_stream_scans(projection)?
            }
            _ => {}
        }
        // The concrete projection already dispatches lifecycle, native-preview,
        // history, round and worker events. Never dispatch their streams twice.
        projection.emit(event)?;
        match event {
            AgentEvent::StreamChunkReceived(_) => {
                if let Some(hooks) = &mut self.mascot_hooks {
                    hooks.lock().notify_stream_chunk()
                }
            }
            AgentEvent::ModelRetryScheduled(e) => {
                if let Some(hooks) = &self.mascot_hooks {
                    hooks.lock().notify_retry()
                }
                projection.emit(
                    &RoundProgressEvent {
                        kind: "retry".into(),
                        attempt: e.attempt,
                        total: e.total,
                        error: e.error.clone(),
                        ..Default::default()
                    }
                    .into(),
                )?;
            }
            AgentEvent::ToolBatchStarted(e) => {
                self.scan_batch = e.calls.iter().filter(|call| scan(call)).count() >= 2;
                self.scan_pairs.get_or_insert_with(Vec::new);
            }
            AgentEvent::ToolBatchFinished(_) => {
                if self.streaming_tools {
                    return Ok(());
                }
                if self
                    .scan_pairs
                    .as_ref()
                    .is_some_and(|items| !items.is_empty())
                {
                    self.render_scan_batch(projection)?
                }
                self.scan_pairs = None;
                self.scan_batch = false;
            }
            AgentEvent::ToolFinished(e) => {
                let name = e.call.tool_name.as_str();
                if name == "poll" {
                    self.render_poll_answer(projection, &e.result)
                } else if (self.scan_batch || self.streaming_tools) && scan(&e.call) {
                    let pairs = self.scan_pairs.get_or_insert_with(Vec::new);
                    pairs.push(e.clone());
                    if self.streaming_tools {
                        let refs = pairs
                            .iter()
                            .map(|pair| (&pair.call, &pair.result))
                            .collect::<Vec<_>>();
                        let rows = render_scan_combined(projection, &refs);
                        projection
                            .dynamic
                            .insert("scans".into(), Arc::new(move || rows.clone()));
                    }
                } else if !(name == "shell"
                    && e.call.args.get("background") == Some(&Value::Bool(true))
                    && e.result.status == "ok")
                {
                    self.render_tool_result(projection, e)?;
                }
                self.clear_tool_zone(projection)
            }
            AgentEvent::ToolStarted(e) => {
                let name = e.call.tool_name.as_str();
                let preview = projection
                    .stream
                    .native_tools
                    .values()
                    .any(|tool| tool.name == name);
                if !preview && !matches!(name, "read" | "grep" | "poll" | "shell" | "subagent") {
                    self.raise_tool_zone(projection, &e.call)
                }
            }
            AgentEvent::ToolCommandReceived(e) => {
                show_command(projection, &e.call, &e.subtitle, false)?
            }
            AgentEvent::PlanUpdated(e) => {
                if !handle_plan_update(projection, &e.plan, self.live)? {
                    show_plan_update(projection, &e.plan, &e.action, e.focus_index)?
                }
            }
            AgentEvent::StatusChanged(e) => self.render_status(projection, e),
            AgentEvent::AgentNotice(e) => self.render_notice(projection, e)?,
            AgentEvent::BackgroundJobProgress(e) => {
                update_background_progress(&mut self.views, projection, &e.job)?
            }
            AgentEvent::BackgroundJobEvent(e) => match e.kind.as_str() {
                "started" => attach_background_job(
                    &mut self.views,
                    projection,
                    &e.job,
                    self.processes.clone(),
                )?,
                "updated" => update_background_job(&mut self.views, projection, &e.job)?,
                "detached" => detach_background_job(&mut self.views, projection, &e.job.id)?,
                _ => {}
            },
            AgentEvent::ActivityChanged(_) => {
                if let Some(refresh) = &projection.refresh_activity {
                    refresh()
                }
            }
            AgentEvent::SubagentStarted(e) => {
                show_subagent_start(projection, e.index, e.total, &e.prompt, &e.model_label);
                if e.total >= 2 {
                    if let Some(hooks) = &self.mascot_hooks {
                        hooks.lock().notify_subagents(e.total as usize)
                    }
                }
            }
            AgentEvent::SubagentStatusChanged(e) => {
                show_subagent_status(projection, e.index, &e.message)
            }
            AgentEvent::SubagentFinished(e) => {
                show_subagent_done(projection, e.index, e.result.as_ref())
            }
            _ => {}
        }
        Ok(())
    }
    pub fn working_detail(call: &ToolCall) -> String {
        if call.tool_name == "shell" {
            return call
                .args
                .get("command")
                .and_then(Value::as_str)
                .unwrap_or(&call.command)
                .to_owned();
        }
        call.args
            .get("path")
            .or_else(|| call.args.get("pattern"))
            .and_then(Value::as_str)
            .unwrap_or_default()
            .into()
    }
    fn raise_tool_zone(&mut self, projection: &mut CliAgentProjection, call: &ToolCall) {
        let started = monotonic();
        let name = if call.tool_name.is_empty() {
            "tool".into()
        } else {
            call.tool_name.clone()
        };
        let detail = Self::working_detail(call);
        self.tool_shell = true;
        projection.dynamic.insert(
            "tool".into(),
            Arc::new(move || {
                let elapsed = monotonic() - started;
                if elapsed < 1.5 {
                    return vec![];
                }
                let mut row = Line::styled(format!("{} ", cfg("symbols.calls")), style("dim_text"));
                row.push_span(Span::styled(name.clone(), strong("accent")));
                if !detail.is_empty() {
                    row.push_span(Span::styled(
                        format!("{}{detail}", cfg("symbols.separator")),
                        style("dim_text"),
                    ))
                }
                row.push_span(Span::styled(
                    format!(" {}", format_duration(elapsed, true, false)),
                    style("secondary"),
                ));
                vec![row]
            }),
        );
    }
    fn clear_tool_zone(&mut self, projection: &mut CliAgentProjection) {
        if self.tool_shell {
            projection.dynamic.shift_remove("tool");
            self.tool_shell = false
        }
    }
    fn render_poll_answer(&self, projection: &mut CliAgentProjection, result: &ToolResult) {
        let mut line = Line::default();
        let mut rows = vec![];
        for text in result.output.trim().split('\n') {
            if let Some(question) = text.strip_prefix("Q: ") {
                line.push_span(Span::styled(
                    format!("  {} {question}", cfg("symbols.question")),
                    strong("accent"),
                ))
            } else if let Some(answer) = text.strip_prefix("A: ") {
                line.push_span(Span::styled(
                    format!("  {} ", cfg("symbols.answer")),
                    style("success"),
                ));
                line.push_span(Span::styled(answer.to_owned(), strong("success")));
                rows.push(std::mem::take(&mut line));
            }
        }
        if !line.spans.is_empty() {
            rows.push(line)
        }
        if !rows.is_empty() {
            // The final answer ends in a newline in Rich's Text. Its blank
            // line is part of the panel, not the surrounding block spacing.
            rows.push(Line::default());
            print_block(projection, poll_answer_panel(rows, _w()));
        }
    }
    pub fn flush_stream_scans(
        &mut self,
        projection: &mut CliAgentProjection,
    ) -> Result<(), String> {
        let n = self.scan_pairs.as_ref().map_or(0, Vec::len);
        if !self.streaming_tools || n == 0 {
            return Ok(());
        }
        projection.dynamic.shift_remove("scans");
        if n == 1 {
            let item = self
                .scan_pairs
                .as_mut()
                .and_then(Vec::pop)
                .expect("one queued scan");
            self.render_tool_result(projection, &item)
        } else {
            self.render_scan_batch(projection)
        }
    }
    fn render_scan_batch(&mut self, projection: &mut CliAgentProjection) -> Result<(), String> {
        let Some(pairs) = self.scan_pairs.as_mut() else {
            return Ok(());
        };
        let refs = pairs
            .iter()
            .map(|event| (&event.call, &event.result))
            .collect::<Vec<_>>();
        show_scan_combined(projection, &refs)?;
        if let Some(hooks) = &mut self.mascot_hooks {
            for item in pairs.iter() {
                hooks.lock().notify_tool_result(&item.result)
            }
        }
        pairs.clear();
        Ok(())
    }
    fn render_notice(
        &self,
        projection: &CliAgentProjection,
        event: &AgentNotice,
    ) -> Result<(), String> {
        if event.code == "agent.interrupted" || event.code.starts_with("autoprune.") {
            return Ok(());
        }
        let message = t(&event.code, &event.parameters)?;
        self.render_status(
            projection,
            &StatusChanged {
                message,
                level: event.level.clone(),
                indent: event.indent,
            },
        );
        Ok(())
    }
    fn render_tool_result(
        &mut self,
        projection: &mut CliAgentProjection,
        event: &ToolFinished,
    ) -> Result<(), String> {
        show_tool_combined(projection, &event.call, &event.result, &event.subtitle, "")?;
        if let Some(hooks) = &mut self.mascot_hooks {
            hooks.lock().notify_tool_result(&event.result)
        }
        Ok(())
    }
    fn render_status(&self, projection: &CliAgentProjection, event: &StatusChanged) {
        let paint = match event.level.as_str() {
            "warning" => style("warning").add_modifier(Modifier::DIM),
            "error" => style("error"),
            "success" => style("success"),
            _ => style("secondary"),
        };
        let indent = " ".repeat(event.indent.max(0) as usize);
        let rows = event
            .message
            .split('\n')
            .enumerate()
            .map(|(i, line)| {
                Line::styled(
                    if i == 0 {
                        format!("{indent}{line}")
                    } else {
                        line.to_owned()
                    },
                    paint,
                )
            })
            .collect();
        print_static(projection, rows);
    }
}

#[cfg(test)]
mod poll_answer_tests {
    use super::*;
    #[test]
    fn notice_panel_wraps_without_dropping_the_last_blank_line() {
        let lines = poll_answer_panel(
            vec![Line::raw("  Choose colors  → Blue, Red"), Line::default()],
            20,
        );
        assert!(lines.len() > 4);
        assert_eq!(
            lines.first().unwrap().to_string(),
            format!("╭{}╮", "─".repeat(18))
        );
        assert_eq!(
            lines[lines.len() - 2].to_string(),
            format!("│{}│", " ".repeat(18))
        );
        assert_eq!(
            lines.last().unwrap().to_string(),
            format!("╰{}╯", "─".repeat(18))
        );
        assert!(lines.iter().all(|line| line.width() == 20));
    }
}
