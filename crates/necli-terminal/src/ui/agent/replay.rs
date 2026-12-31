use super::super::transcript_links::{clipboard_links, TranscriptBlock, TranscriptLink};
use super::render_store::{deserialize_tool_call, deserialize_tool_result, RenderStore};
use crate::interfaces::cli::ui::configuration::themes::ansi_style;
use crate::{
    application::sessions::{
        session::{Message, Session},
        transcript::{message_tool_calls, pair_tool_results, parse_tool_results},
    },
    core::models::{
        primitives::JsonMap,
        tools::{ToolCall, ToolResult},
    },
    interfaces::{
        cli::commands::history_display::HistoryStart, shared::localization::Localization,
    },
};
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

const BACKGROUND_FINISHED: &str = "[BACKGROUND WORK FINISHED]";

fn history_text_size(value: &Value) -> usize {
    match value {
        Value::String(s) => s.chars().count(),
        Value::Object(o) => o.values().map(history_text_size).sum(),
        Value::Array(a) => a.iter().map(history_text_size).sum(),
        _ => 0,
    }
}
fn result_record(result: &JsonMap) -> &JsonMap {
    result
        .get("execution_record")
        .and_then(|r| r.get("result"))
        .and_then(Value::as_object)
        .unwrap_or(result)
}
pub fn message_history_size(message: &Message) -> Result<usize, String> {
    let content = message.content()?;
    Ok(match message.role.as_str() {
        "assistant" => content.chars().count() + message.reasoning()?.chars().count(),
        "user" if !message.synthetic && !content.starts_with(BACKGROUND_FINISHED) => {
            content.chars().count()
        }
        "tool_call" => {
            let calls = message.tool_calls()?;
            if calls.is_empty() {
                content.chars().count()
            } else {
                calls
                    .iter()
                    .flat_map(|c| c.values())
                    .map(history_text_size)
                    .sum()
            }
        }
        "tool_result" | "background_result" => {
            let mut size = if message.role == "background_result" {
                message
                    .tool_calls()?
                    .iter()
                    .flat_map(|c| c.values())
                    .map(history_text_size)
                    .sum()
            } else {
                0
            };
            let results = message.tool_results()?;
            if results.is_empty() {
                size += content.chars().count();
            } else {
                for result in &results {
                    let record = result_record(result);
                    for key in ["output", "data"] {
                        size += record.get(key).map(history_text_size).unwrap_or_default();
                    }
                }
            }
            size
        }
        "worked" => content.chars().count(),
        _ => 0,
    })
}

pub fn session_history_tail_start(session: &Session, max_chars: usize) -> Result<usize, String> {
    let messages = &session.messages;
    let mut start = messages.len();
    let mut size = 0usize;
    for (i, message) in messages.iter().enumerate().rev() {
        let next = message_history_size(message)?;
        if size.saturating_add(next) > max_chars && start < messages.len() {
            break;
        }
        size = size.saturating_add(next);
        start = i;
    }
    let mut needed = BTreeSet::new();
    let mut legacy_result = false;
    for message in messages[start..].iter().rev() {
        match message.role.as_str() {
            "user" => {
                needed.clear();
                legacy_result = false;
            }
            "tool_result" => {
                let results = message.tool_results()?;
                if results.is_empty() {
                    legacy_result = true;
                }
                for result in &results {
                    let id = result_record(result)
                        .get("source_call_id")
                        .and_then(Value::as_str)
                        .unwrap_or_default();
                    if id.is_empty() {
                        legacy_result = true;
                    } else {
                        needed.insert(id.to_owned());
                    }
                }
            }
            "tool_call" => {
                for call in message_tool_calls(message)? {
                    needed.remove(&call.id);
                }
                legacy_result = false;
            }
            _ => {}
        }
    }
    if !needed.is_empty() || legacy_result {
        for (i, message) in messages[..start].iter().enumerate().rev() {
            if message.role == "user" {
                break;
            }
            if message.role != "tool_call" {
                continue;
            }
            start = i;
            for call in message_tool_calls(message)? {
                needed.remove(&call.id);
            }
            if needed.is_empty() {
                break;
            }
        }
    }
    Ok(start)
}

fn flush_pending(store: &mut RenderStore, pending: &mut Vec<ToolCall>) -> Result<(), String> {
    for call in std::mem::take(pending) {
        if call.tool_name != "finish" {
            store.add_command_only(&call, "")?;
        }
    }
    Ok(())
}
fn append_tool_pairs(
    store: &mut RenderStore,
    pairs: Vec<(ToolCall, ToolResult)>,
) -> Result<(), String> {
    let scans = pairs
        .iter()
        .filter(|(call, _)| matches!(call.tool_name.as_str(), "read" | "grep"))
        .map(|(a, b)| (a, b))
        .collect::<Vec<_>>();
    for (call, result) in &pairs {
        if call.tool_name == "finish"
            || super::tool_view::is_subagent_launch(call, result)
            || (scans.len() >= 2 && matches!(call.tool_name.as_str(), "read" | "grep"))
        {
            continue;
        }
        store.add_tool(call, Some(result), "")?;
    }
    if scans.len() >= 2 {
        store.add_scan_group(&scans)?;
    }
    Ok(())
}

pub fn build_session_render_store(
    session: &Session,
    start_index: usize,
) -> Result<RenderStore, String> {
    let mut store = RenderStore::default();
    if session.latest_compression().is_some() {
        if let Some(archive) = session.archive_payloads.clone() {
            let id = session.id.clone();
            store.archive_session =
                Some(std::sync::Arc::new(move |payloads| archive(&id, payloads)));
        }
    }
    if start_index != 0 {
        store.add(
            "history_omitted",
            json!({"count":start_index}).as_object().unwrap().clone(),
        )?;
    }
    let mut pending = Vec::new();
    for message in session.messages.iter().skip(start_index) {
        let content = message.content()?;
        if message.role == "assistant" {
            let reasoning = message.reasoning()?;
            if !reasoning.is_empty() {
                store.add_reasoning(&reasoning)?;
            }
            if !content.trim().is_empty() {
                store.add_assistant_block(&content, "", 0)?;
            }
            continue;
        }
        let records = message.tool_results()?;
        let calls = message.tool_calls()?;
        if content.trim().is_empty() && calls.is_empty() && records.is_empty() {
            continue;
        }
        match message.role.as_str() {
            "user" if !message.synthetic && !content.starts_with(BACKGROUND_FINISHED) => {
                flush_pending(&mut store, &mut pending)?;
                let stamp = format_local(message.timestamp, false).unwrap_or_default();
                let stamp = stamp.rsplit(' ').next().unwrap_or_default();
                if content.contains("[image") {
                    let attachments = message
                        .attachments()
                        .unwrap_or_default()
                        .into_iter()
                        .filter(|a| {
                            a.get(crate::interfaces::shared::clipboard_images::HISTORY_MARKER)
                                .is_some()
                        })
                        .collect::<Vec<_>>();
                    if !attachments.is_empty() {
                        store.add(
                            "user",
                            json!({"text": content, "time": stamp, "clipboard": attachments})
                                .as_object()
                                .cloned()
                                .unwrap_or_default(),
                        )?;
                        continue;
                    }
                }
                store.add_user(&content, stamp)?;
            }
            "worked" => {
                let value: Value =
                    serde_json::from_str(&content).map_err(|error| error.to_string())?;
                store.add("working", value.as_object().cloned().unwrap_or_default())?;
            }
            "tool_call" => pending.extend(message_tool_calls(message)?),
            "tool_result" | "background_result" => {
                let results = if records.is_empty() {
                    parse_tool_results(&content)
                } else {
                    records
                        .iter()
                        .map(|record| deserialize_tool_result(result_record(record)))
                        .collect::<Result<Vec<_>, _>>()?
                };
                if message.role == "background_result" {
                    append_tool_pairs(
                        &mut store,
                        pair_tool_results(&mut message_tool_calls(message)?, results),
                    )?;
                } else {
                    append_tool_pairs(&mut store, pair_tool_results(&mut pending, results))?;
                }
            }
            _ => {}
        }
    }
    flush_pending(&mut store, &mut pending)?;
    Ok(store)
}

pub fn history_blocks(
    session: &Session,
    start: HistoryStart,
    settings: std::sync::Arc<dyn crate::core::ports::settings::SettingsPort>,
) -> Result<Vec<String>, String> {
    let store = session_history_store(session, start)?;
    Ok(super::super::configuration::legacy_read::use_ui_settings(
        settings,
        || {
            let options = ReplayOptions::default();
            let mut renderer = ReplayRenderer::new(&options);
            let mut blocks: Vec<_> = renderer
                .groups(&store)
                .map(|item| renderer.render(item))
                .filter(|text| !text.is_empty())
                .collect();
            if let Some(last) = blocks.last_mut() {
                last.push('\n');
            }
            blocks
        },
    ))
}

pub fn session_history_store(
    session: &Session,
    start: HistoryStart,
) -> Result<RenderStore, String> {
    let index = match start {
        HistoryStart::None => return Ok(RenderStore::default()),
        HistoryStart::Tail => session_history_tail_start(session, 1_000_000)?,
        HistoryStart::Full => 0,
    };
    build_session_render_store(session, index)
}

pub fn replay_blocks(
    store: &RenderStore,
    localization: &Localization<'_>,
) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    for item in &store.items {
        let payload = item.payload.materialize()?;
        let text = |key| payload.get(key).and_then(Value::as_str).unwrap_or_default();
        match item.kind.as_str() {
            "user" => lines.push(format!("› {}", text("text"))),
            "assistant" | "reasoning" => lines.push(text("text").into()),
            "tool" | "command_only" => {
                let call = payload
                    .get("call")
                    .and_then(Value::as_object)
                    .map(deserialize_tool_call)
                    .unwrap_or_default();
                let result = payload
                    .get("result")
                    .and_then(Value::as_object)
                    .map(deserialize_tool_result)
                    .transpose()?;
                let label = if call.command.is_empty() {
                    call.tool_name
                } else {
                    call.command
                };
                lines.push(format!("$ {label}"));
                if let Some(result) = result {
                    if !result.output.is_empty() {
                        lines.push(result.output);
                    }
                }
            }
            "scan_group" => {
                for pair in payload
                    .get("pairs")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                {
                    if let Some(result) = pair["result"].as_object() {
                        let result = deserialize_tool_result(result)?;
                        lines.push(format!("$ {}\n{}", result.name, result.output));
                    }
                }
            }
            "history_omitted" => lines.push(localization.t(
                "sh.history_omitted",
                json!({"count":payload["count"]}).as_object().unwrap(),
            )?),
            _ => {}
        }
    }
    Ok(lines)
}

// Terminal replay uses an explicit per-call sink. This keeps nested captures and
// interleaved Tokio tasks separate and does not borrow a shell across a yield.
use super::{
    super::{
        configuration::legacy_read::current_ui_settings,
        rendering::{Renderable, RichBridge},
        text_layout::visible_width,
    },
    markdown::ResponseMarkdown,
    minimal,
    plan_view::render_plan_panel,
    projection::CliAgentProjection,
    projection_context::{get_cli_projection, SharedProjection},
    render_store::RenderItem,
    stream_view::render_reasoning_panel,
    tool_view::{_show_tool_compact, render_md_panel, render_scan_combined, tool_title_link},
    working_view::{cfg, strong, style, tr, tr_args, WorkingRound},
};
use crate::{
    core::models::{
        archive::PayloadMapping,
        planning::{Plan, PlanStep, StepStatus},
    },
    interfaces::shared::time::format_local,
};
use ratatui::text::{Line, Text};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

#[derive(Clone, Debug)]
pub struct ReplayOptions {
    pub width: usize,
    pub color_system: String,
    pub expand: bool,
    pub max_chars: Option<usize>,
    pub batch_size: usize,
    pub batch_ms: f64,
    pub redraw: bool,
}
impl Default for ReplayOptions {
    fn default() -> Self {
        Self {
            width: crossterm::terminal::size()
                .map(|v| v.0 as usize)
                .unwrap_or(80),
            color_system: "truecolor".into(),
            expand: false,
            max_chars: None,
            batch_size: 8,
            batch_ms: 25.,
            redraw: false,
        }
    }
}
pub fn set_welcome_capture(capture: String, projection: &mut CliAgentProjection) {
    projection.welcome_capture = Some(capture);
}
fn welcome_text(value: Option<&str>) -> String {
    let Some(text) = value.filter(|s| !s.is_empty()) else {
        return String::new();
    };
    if text.ends_with('\n') {
        text.to_owned()
    } else {
        format!("{text}\n")
    }
}
pub fn replay_welcome() -> String {
    get_cli_projection()
        .and_then(|p| {
            p.try_lock()
                .map(|s| welcome_text(s.welcome_capture.as_deref()))
        })
        .unwrap_or_default()
}
pub fn clear_terminal() -> &'static str {
    "\x1b[2J\x1b[H\x1b[3J"
}
fn tool_item(item: &RenderItem) -> bool {
    matches!(item.kind.as_str(), "tool" | "command_only" | "scan_group")
}

struct ActiveReplay {
    owner: Option<SharedProjection>,
    previous: bool,
}
impl Drop for ActiveReplay {
    fn drop(&mut self) {
        if let Some(p) = &self.owner {
            p.lock().replay_active = self.previous;
        }
    }
}
/// Keep a local rendering projection. No archive or live state is ever modified
/// by the compact tool and Markdown renderers used during replay.
struct ReplayRenderer<'a> {
    options: &'a ReplayOptions,
    bridge: RichBridge,
    state: CliAgentProjection,
    _active: ActiveReplay,
    minimal: bool,
}
impl<'a> ReplayRenderer<'a> {
    fn new(options: &'a ReplayOptions) -> Self {
        let mut state = CliAgentProjection {
            expanded_preview: options.expand,
            replay_active: true,
            ..Default::default()
        };
        let mut active = ActiveReplay {
            owner: None,
            previous: false,
        };
        if let Some(owner) = get_cli_projection() {
            if let Some(mut bound) = owner.try_lock() {
                state.welcome_capture = bound.welcome_capture.clone();
                state.diagnostics = bound.diagnostics.clone();
                state.context = bound.context.clone();
                state.session = bound.session.clone();
                state.latex_converter = bound.latex_converter.clone();
                active.previous = bound.replay_active;
                active.owner = Some(owner.clone());
                bound.replay_active = true;
                bound.expanded_preview = options.expand;
            }
        }
        Self {
            options,
            state,
            bridge: RichBridge::new(&options.color_system),
            _active: active,
            minimal: minimal::enabled(current_ui_settings().as_ref()),
        }
    }
    fn diagnose(&self, name: &str, message: &str, values: Value) {
        if let Some(sink) = &self.state.diagnostics {
            sink.record("debug", name, message, values.as_object().unwrap());
        }
    }
    fn ansi(&self, lines: Vec<Line<'static>>) -> String {
        if lines.is_empty() {
            return String::new();
        }
        let width = self.options.width.clamp(1, u16::MAX as usize) as u16;
        let mut out = String::new();
        // Bound Ratatui's backing allocation for long archived transcripts.
        for row in lines {
            // A colored, full-width blank row is the top/bottom padding of
            // a code block. Rewrapping an all-space line adds a phantom row.
            if row.width() == usize::from(width)
                && row.spans.iter().all(|span| span.content.trim().is_empty())
            {
                out.push_str(&self.bridge.preformatted_ansi(&[row]));
                out.push('\n');
                continue;
            }
            out.push_str(
                &self
                    .bridge
                    .to_ansi(&Renderable::Styled(Text::from(row)), width),
            );
            out.push('\n');
        }
        out
    }
    fn welcome(&self) -> String {
        welcome_text(self.state.welcome_capture.as_deref())
    }
    fn plan(&self, value: &Value, focus: Option<&Value>) -> Vec<Line<'static>> {
        let mut plan = Plan::new(value["goal"].as_str().unwrap_or(""));
        for step in value["steps"].as_array().into_iter().flatten() {
            let status = step
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or("pending");
            let status = status.parse().unwrap_or_else(|_| {
                self.diagnose(
                    "ui.replay.invalid_plan_status",
                    "Invalid replay plan status",
                    json!({"status":format!("'{status}'")}),
                );
                StepStatus::Pending
            });
            plan.steps.push(PlanStep {
                title: step["title"].as_str().unwrap_or_default().into(),
                status,
            });
        }
        if plan.steps.is_empty() {
            return vec![];
        }
        let focus = focus.filter(|v| !v.is_null()).and_then(|v| {
            let index = v
                .as_i64()
                .or_else(|| v.as_str().and_then(|s| s.parse().ok()));
            if index.is_none() {
                self.diagnose(
                    "ui.replay.invalid_plan_focus",
                    "Invalid replay plan focus index",
                    json!({"focus_index":v.to_string()}),
                );
            }
            index
        });
        render_plan_panel(&plan, focus, self.options.expand, false, "")
    }
    fn working(&self, p: &JsonMap) -> Vec<Line<'static>> {
        let value = |key: &str| p.get(key).and_then(Value::as_i64).unwrap_or_default();
        let model = p.get("model").and_then(Value::as_str).unwrap_or_default();
        let mut round = WorkingRound::new(model, 0);
        round.active = false;
        round.started_at = 0.;
        round.finished_at = Some(p.get("elapsed").and_then(Value::as_f64).unwrap_or_default());
        round.outcome = p
            .get("outcome")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or("worked")
            .into();
        round.ai_requests = value("ai_requests");
        round.declared_calls = value("calls").max(0) as usize;
        round.input_tokens = value("input_tokens");
        round.cache_read_tokens = value("cache_read_tokens");
        let split = p.contains_key("input_tokens") || p.contains_key("output_tokens");
        let output = if split {
            value("output_tokens")
        } else {
            value("tokens")
        };
        if !split || p.get("output_estimated") == Some(&Value::Bool(true)) {
            round.estimated_output_tokens = output;
        } else {
            round.output_tokens = output;
        }
        round.subagent_input_tokens = value("subagent_input_tokens");
        round.subagent_output_tokens = value("subagent_output_tokens");
        round.subagent_cache_read_tokens = value("subagent_cache_read_tokens");
        round.subagent_ai_requests = value("subagent_ai_requests");
        round.subagent_calls = value("subagent_calls");
        round.cost = p.get("cost").and_then(Value::as_f64);
        round.subagent_cost = p.get("subagent_cost").and_then(Value::as_f64);
        let mut lines = round.render(true);
        if let Some(error) = p.get("error").and_then(Value::as_str) {
            let label = super::working_view::tr("status.agent_error");
            lines.push(Line::styled(
                format!("{label}: {error}"),
                super::working_view::style("error"),
            ));
        }
        lines
    }
    fn groups<'s>(
        &self,
        store: &'s RenderStore,
    ) -> impl DoubleEndedIterator<Item = &'s [RenderItem]> {
        let minimal = self.minimal;
        store
            .items
            .chunk_by(move |a, b| minimal && tool_item(a) && tool_item(b))
    }
    fn item(
        &mut self,
        items: &[RenderItem],
        clipboard_dir: Option<&Path>,
        links: Option<&mut Vec<TranscriptLink>>,
    ) -> Result<String, String> {
        let item = &items[0];
        if self.minimal && tool_item(item) {
            let mut summary = minimal::Summary::default();
            for item in items {
                let payload = item.payload.materialize()?;
                let mut add = |pair: &JsonMap| {
                    if let Some(call) = pair.get("call") {
                        if let Some(name) = call["tool_name"].as_str() {
                            let status = pair
                                .get("result")
                                .and_then(|r| r["status"].as_str())
                                .unwrap_or("skipped");
                            summary.add(name, call["args"]["path"].as_str(), status);
                        }
                    }
                };
                if let Some(pairs) = payload.get("pairs").and_then(Value::as_array) {
                    for pair in pairs.iter().filter_map(Value::as_object) {
                        add(pair);
                    }
                } else {
                    add(&payload);
                }
            }
            let rows = summary.rows();
            if rows.is_empty() {
                return Ok(String::new());
            }
            return Ok(format!("\n{}", self.ansi(rows)));
        }
        if item.kind == "raw_console" {
            return Ok(String::new());
        }
        let payload = item.payload.materialize()?;
        let text = |key: &str| payload.get(key).and_then(Value::as_str).unwrap_or_default();
        let width = self.options.width.max(1);
        let mut leading = true;
        let rows = match item.kind.as_str() {
            "history_omitted" => {
                let count = payload.get("count").ok_or("Missing history count")?;
                leading = false;
                vec![Line::styled(
                    tr_args("sh.history_omitted", json!({"count":count})),
                    style("muted"),
                )]
            }
            "user" if !text("text").is_empty() => {
                let content = text("text");
                let time = text("time");
                if let (Some(dir), Some(links), Some(attachments)) = (
                    clipboard_dir,
                    links,
                    payload.get("clipboard").and_then(Value::as_array),
                ) {
                    let clipboard = clipboard_links(content, attachments, dir);
                    if !clipboard.is_empty() {
                        let settings = current_ui_settings();
                        let prefix = super::super::prompt::InputPrompt::mode_prefix(
                            settings.as_ref(),
                            "agent",
                        );
                        let mut block = super::super::prompt::render_echo_block_with_links(
                            settings.as_ref(),
                            content,
                            time,
                            &prefix,
                            width,
                            true,
                            &clipboard,
                        );
                        block.prepend_blank();
                        *links = block.links;
                        return Ok(block.text);
                    }
                }
                return Ok(format!("\n{}", print_user_line(content, time, width)));
            }
            "assistant" if !text("text").trim().is_empty() => {
                let number = match payload.get("message_num") {
                    Some(Value::String(s)) if !s.is_empty() => {
                        s.parse::<i64>().map_err(|e| e.to_string())?
                    }
                    v => v.and_then(Value::as_i64).unwrap_or(0),
                };
                render_md_panel(
                    &mut self.state,
                    text("text"),
                    text("subtitle"),
                    number,
                    width,
                )?
            }
            "tool" | "command_only" => {
                let Some(call) = payload
                    .get("call")
                    .and_then(Value::as_object)
                    .filter(|c| !c.is_empty())
                else {
                    return Ok(String::new());
                };
                let call = deserialize_tool_call(call);
                if call.tool_name == "plan" {
                    return Ok(String::new());
                }
                let result = if item.kind == "tool" {
                    payload
                        .get("result")
                        .and_then(Value::as_object)
                        .filter(|r| !r.is_empty())
                        .map(deserialize_tool_result)
                        .transpose()?
                } else {
                    None
                };
                let rows = _show_tool_compact(
                    &self.state,
                    &call,
                    result.as_ref(),
                    result.is_none() && text("subtitle").to_lowercase().contains("skipped"),
                    "",
                    width,
                );
                if let (Some(links), Some(result), Some(title)) =
                    (links, result.as_ref(), rows.first())
                {
                    links.extend(tool_title_link(&self.state, &call, result, title, width, 1));
                }
                rows
            }
            "scan_group" => {
                let mut pairs = Vec::new();
                for pair in payload
                    .get("pairs")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                {
                    if let (Some(call), Some(result)) =
                        (pair["call"].as_object(), pair["result"].as_object())
                    {
                        if !call.is_empty() && !result.is_empty() {
                            pairs.push((
                                deserialize_tool_call(call),
                                deserialize_tool_result(result)?,
                            ));
                        }
                    }
                }
                if pairs.is_empty() {
                    return Ok(String::new());
                }
                render_scan_combined(
                    &self.state,
                    &pairs.iter().map(|(c, r)| (c, r)).collect::<Vec<_>>(),
                )
            }
            "reasoning" if !text("text").trim().is_empty() => {
                render_reasoning_panel(text("text"), width, self.options.expand)
            }
            "plan" if self.minimal => return Ok(String::new()),
            "plan" => self.plan(
                payload.get("plan").unwrap_or(&Value::Null),
                payload.get("focus_index"),
            ),
            "worked" if !text("label").is_empty() => {
                return Ok(worked_label(
                    text("label"),
                    width,
                    self.options.color_system != "none",
                ));
            }
            "working" => self.working(&payload),
            "compressed" => compression_marker(
                text("summary"),
                payload
                    .get("timestamp")
                    .and_then(Value::as_f64)
                    .filter(|v| *v != 0.)
                    .unwrap_or(item.ts),
                width,
            ),
            _ => return Ok(String::new()),
        };
        if rows.is_empty() {
            return Ok(String::new());
        }
        Ok(format!(
            "{}{}",
            if leading { "\n" } else { "" },
            self.ansi(rows)
        ))
    }
    fn render_item(
        &mut self,
        item: &[RenderItem],
        clipboard_dir: Option<&Path>,
        links: Option<&mut Vec<TranscriptLink>>,
    ) -> String {
        self.item(item, clipboard_dir, links)
            .unwrap_or_else(|error| {
                self.diagnose(
                    "ui.replay.item_failed",
                    "Replay item could not be rendered",
                    json!({"error":error,"error_type":"ValueError","kind":item[0].kind}),
                );
                String::new()
            })
    }
    fn render(&mut self, item: &[RenderItem]) -> String {
        self.render_item(item, None, None)
    }
    fn render_owned(
        &mut self,
        item: &[RenderItem],
        clipboard_dir: Option<&Path>,
    ) -> TranscriptBlock {
        let mut links = Vec::new();
        let text = self.render_item(item, clipboard_dir, Some(&mut links));
        TranscriptBlock { text, links }
    }

    fn tail_prefix(&self, omitted: usize) -> String {
        let mut out = String::new();
        if self.options.redraw {
            out.push_str(clear_terminal());
        }
        out.push_str(&self.welcome());
        if omitted > 0 {
            out.push_str(&self.ansi(vec![Line::styled(
                tr_args("sh.replay_tail_omitted", json!({"count":omitted})),
                style("muted"),
            )]));
        }
        out
    }
    fn finish_tail(&self, parts: Vec<String>, omitted: usize) -> String {
        let mut out = self.tail_prefix(omitted);
        for part in parts.into_iter().rev() {
            out.push_str(&part);
        }
        out.push('\n');
        out
    }
}
/// Count terminal-visible Unicode text (including hard line breaks) rather than
/// control bytes. Both ST and BEL are valid OSC terminators.
pub fn strip_sequences(text: &str) -> String {
    static SEQUENCES: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))").unwrap()
    });
    SEQUENCES.replace_all(text, "").into_owned()
}

fn worked_label(label: &str, width: usize, colors: bool) -> String {
    use unicode_segmentation::UnicodeSegmentation;
    static TAG: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"\[(/(?:[a-z]+)?|(?:bold|italic|underline|dim|strike|link=[^\s\]]+)(?: (?:bold|italic|underline|dim|strike|link=[^\s\]]+))*)\]").unwrap()
    });
    fn append(out: &mut String, column: &mut usize, text: &str, width: usize) {
        for part in text.graphemes(true) {
            if part == "\n" {
                out.push('\n');
                *column = 0;
                continue;
            }
            if part.chars().any(char::is_control) {
                continue;
            }
            let size = visible_width(part);
            if *column != 0 && *column + size > width {
                out.push('\n');
                *column = 0;
            }
            out.push_str(part);
            *column += size;
        }
    }
    let label = strip_sequences(label);
    let timer = cfg("symbols.timer");
    let timer = if timer.is_empty() {
        "⏱"
    } else {
        timer.as_str()
    };
    let base = if colors {
        ansi_style("timer", None).unwrap_or_default()
    } else {
        String::new()
    };
    let mut out = format!("\n{base}{timer} ");
    let mut column = visible_width(timer) + 1;
    let mut active: Vec<(String, bool)> = vec![];
    let mut offset = 0;
    for capture in TAG.captures_iter(&label) {
        let event = capture.get(0).unwrap();
        append(&mut out, &mut column, &label[offset..event.start()], width);
        offset = event.end();
        let tag = &capture[1];
        if tag.starts_with('/') {
            if let Some((_, linked)) = active.pop() {
                if linked {
                    out.push_str("\x1b]8;;\x1b\\");
                }
                if colors {
                    out.push_str("\x1b[0m");
                    out.push_str(&base);
                }
                for (style, _) in &active {
                    out.push_str(style);
                }
            }
            continue;
        }
        let mut style = String::new();
        let mut linked = false;
        for term in tag.split_whitespace() {
            if let Some(link) = term.strip_prefix("link=") {
                if colors
                    && !link.chars().any(char::is_control)
                    && url::Url::parse(link)
                        .ok()
                        .is_some_and(|u| matches!(u.scheme(), "http" | "https" | "mailto"))
                {
                    style.push_str(&format!("\x1b]8;;{link}\x1b\\"));
                    linked = true;
                }
            } else if colors {
                style.push_str(match term {
                    "bold" => "\x1b[1m",
                    "italic" => "\x1b[3m",
                    "underline" => "\x1b[4m",
                    "dim" => "\x1b[2m",
                    "strike" => "\x1b[9m",
                    _ => "",
                });
            }
        }
        out.push_str(&style);
        active.push((style, linked));
    }
    append(&mut out, &mut column, &label[offset..], width);
    if active.iter().any(|(_, link)| *link) {
        out.push_str("\x1b]8;;\x1b\\");
    }
    if colors {
        out.push_str("\x1b[0m");
    }
    out.push('\n');
    out
}

/// Submit the same padded block irrespective of historical status snapshots.
/// No cursor movement or clear-screen sequences from submitted text are replayed.
pub fn print_user_line(text: &str, time: &str, width: usize) -> String {
    let settings = current_ui_settings();
    let prefix = super::super::prompt::InputPrompt::mode_prefix(settings.as_ref(), "agent");
    super::super::prompt::render_echo_block(settings.as_ref(), text, time, &prefix, width, false)
}
pub fn compression_marker(summary: &str, timestamp: f64, width: usize) -> Vec<Line<'static>> {
    let bar = Line::styled(cfg("symbols.horizontal").repeat(width), style("muted"));
    let timestamp = format_local(timestamp, false).unwrap_or_default();
    let stamp = timestamp.rsplit(' ').next().unwrap_or_default();
    let mut lines = vec![
        bar.clone(),
        Line::styled(
            format!(
                "{} {}{}{stamp}",
                cfg("symbols.compressed"),
                tr("sh.compressed"),
                cfg("symbols.separator")
            ),
            strong("warning"),
        ),
    ];
    lines.extend(ResponseMarkdown::new(summary, false).render(width));
    lines.push(bar);
    lines.push(Line::default());
    lines
}
pub async fn print_compressed_marker(
    summary: &str,
    projection: &mut CliAgentProjection,
    options: &ReplayOptions,
    mut emit: impl FnMut(String),
) -> Result<(), String> {
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64();
    let store = &mut projection.render_store;
    store.items.push(RenderItem {
        kind: "compressed".into(),
        payload: PayloadMapping::Resident(json!({"summary":summary}).as_object().unwrap().clone()),
        ts: timestamp,
    });
    if let Some(archiver) = store.archive_session.clone() {
        if let Err(e) = store.archive(archiver).await {
            if let Some(sink) = &projection.diagnostics {
                sink.record(
                    "debug",
                    "ui.replay.archive_failed",
                    "Could not archive terminal replay",
                    json!({"error":e,"error_type":"OSError"})
                        .as_object()
                        .unwrap(),
                );
            }
        }
    }
    let settings = current_ui_settings();
    let summary = summary.to_owned();
    let opts = options.clone();
    let rendered = tokio::task::spawn_blocking(move || {
        super::super::configuration::legacy_read::use_ui_settings(settings, || {
            let renderer = ReplayRenderer::new(&opts);
            renderer.ansi(compression_marker(&summary, timestamp, opts.width))
        })
    })
    .await
    .map_err(|e| e.to_string())?;
    emit(rendered);
    Ok(())
}
/// Synchronous replay. Build the entire frame before writing to the terminal.
pub fn replay(
    store: &RenderStore,
    options: &ReplayOptions,
    mut emit: impl FnMut(String),
) -> Result<(), String> {
    if store.is_empty() {
        return Ok(());
    }
    let mut renderer = ReplayRenderer::new(options);
    if let Some(budget) = options.max_chars {
        let mut parts = vec![];
        let mut chars = 0usize;
        let mut omitted = store.len();
        for item in renderer.groups(store).rev() {
            let block = renderer.render(item);
            let size = strip_sequences(&block).chars().count();
            if size != 0 && chars != 0 && chars.saturating_add(size) > budget {
                break;
            }
            omitted -= item.len();
            parts.push(block);
            chars = chars.saturating_add(size);
            if size != 0 && chars >= budget {
                break;
            }
        }
        emit(renderer.finish_tail(parts, omitted));
    } else {
        let mut out = renderer.welcome();
        for item in renderer.groups(store) {
            out.push_str(&renderer.render(item));
        }
        out.push('\n');
        emit(out);
    }
    Ok(())
}
/// Render the terminal history with typed annotations for files owned by
/// the selected session. The default/export replay still carries plain text.
pub(crate) fn replay_owned(
    store: &RenderStore,
    options: &ReplayOptions,
    clipboard_dir: Option<&Path>,
) -> Vec<TranscriptBlock> {
    if store.is_empty() {
        return Vec::new();
    }
    let mut renderer = ReplayRenderer::new(options);
    let mut parts = Vec::new();
    let prefix = if let Some(budget) = options.max_chars {
        let mut chars = 0usize;
        let mut omitted = store.len();
        for item in renderer.groups(store).rev() {
            let block = renderer.render_owned(item, clipboard_dir);
            let size = strip_sequences(&block.text).chars().count();
            if size != 0 && chars != 0 && chars.saturating_add(size) > budget {
                break;
            }
            omitted -= item.len();
            parts.push(block);
            chars = chars.saturating_add(size);
            if size != 0 && chars >= budget {
                break;
            }
        }
        parts.reverse();
        renderer.tail_prefix(omitted)
    } else {
        for item in renderer.groups(store) {
            parts.push(renderer.render_owned(item, clipboard_dir));
        }
        renderer.welcome()
    };
    let mut result = TranscriptBlock::plain(prefix);
    let mut lines = result.text.bytes().filter(|&b| b == b'\n').count();
    for mut block in parts {
        // The normal renderer terminates each block with one or more
        // newlines. Refuse an anchor at a joined partial row.
        let complete = result.text.is_empty() || result.text.ends_with('\n');
        for mut link in block.links.drain(..) {
            if complete || link.row > 0 {
                link.row += lines;
                result.links.push(link);
            }
        }
        lines += block.text.bytes().filter(|&b| b == b'\n').count();
        result.text.push_str(&block.text);
    }
    result.text.push('\n');
    vec![result]
}

/// Yield between batches. A bounded redraw is always emitted atomically, so
/// unrelated status frames cannot land between terminal clearing and history.
pub async fn replay_async(
    store: &RenderStore,
    options: &ReplayOptions,
    mut emit: impl FnMut(String),
) -> Result<(), String> {
    if options.redraw && options.max_chars.is_none() {
        return Err("redraw requires a bounded history replay".into());
    }
    if store.is_empty() && !options.redraw {
        return Ok(());
    }
    if options.batch_size < 1 || options.batch_ms <= 0. {
        return Err("replay batch limits must be positive".into());
    }
    let mut renderer = ReplayRenderer::new(options);
    let elapsed = |start: Instant| start.elapsed().as_secs_f64() * 1000. >= options.batch_ms;
    if let Some(budget) = options.max_chars {
        let mut parts = vec![];
        let mut chars = 0usize;
        let mut start = Instant::now();
        let mut omitted = store.len();
        for item in renderer.groups(store).rev() {
            let block = renderer.render(item);
            let size = strip_sequences(&block).chars().count();
            if size != 0 && chars != 0 && chars.saturating_add(size) > budget {
                break;
            }
            omitted -= item.len();
            parts.push(block);
            chars = chars.saturating_add(size);
            if !options.redraw && (parts.len() % options.batch_size == 0 || elapsed(start)) {
                tokio::task::yield_now().await;
                start = Instant::now();
            }
            if size != 0 && chars >= budget {
                break;
            }
        }
        emit(renderer.finish_tail(parts, omitted));
    } else {
        let welcome = renderer.welcome();
        if !welcome.is_empty() {
            emit(welcome);
        }
        let mut groups = renderer.groups(store).peekable();
        while groups.peek().is_some() {
            let start = Instant::now();
            let mut part = String::new();
            for group in groups.by_ref().take(options.batch_size) {
                part.push_str(&renderer.render(group));
                if elapsed(start) {
                    break;
                }
            }
            if groups.peek().is_none() {
                part.push('\n');
            }
            if !part.is_empty() {
                emit(part);
            }
            if groups.peek().is_some() {
                tokio::task::yield_now().await;
            }
        }
    }
    Ok(())
}
pub fn print_session_history(
    session: &Session,
    store: &mut RenderStore,
    options: &ReplayOptions,
    emit: impl FnMut(String),
) -> Result<(), String> {
    *store = build_session_render_store(session, 0)?;
    replay(store, options, emit)
}
pub async fn print_session_history_async(
    session: &Session,
    store: &mut RenderStore,
    start: Option<usize>,
    options: &ReplayOptions,
    emit: impl FnMut(String),
) -> Result<(), String> {
    let Some(start) = start else {
        store.clear();
        return Ok(());
    };
    *store = build_session_render_store(session, start)?;
    replay_async(store, options, emit).await
}
pub(crate) async fn print_owned_session_history(
    store: &RenderStore,
    clipboard_dir: Option<&Path>,
    updates: &tokio::sync::mpsc::UnboundedSender<super::super::shell::ShellUpdate>,
) {
    use super::super::shell::ShellUpdate;
    let options = ReplayOptions::default();
    let mut renderer = ReplayRenderer::new(&options);
    let mut first = true;
    let mut groups = renderer.groups(store).peekable();
    loop {
        let started = Instant::now();
        let mut blocks = Vec::new();
        for item in groups.by_ref().take(options.batch_size) {
            let block = renderer.render_owned(item, clipboard_dir);
            if !block.text.is_empty() {
                blocks.push(block);
            }
            if started.elapsed().as_secs_f64() * 1000. >= options.batch_ms {
                break;
            }
        }
        let done = groups.peek().is_none();
        if done {
            if let Some(block) = blocks.last_mut() {
                block.text.push('\n');
            } else if !first {
                blocks.push(TranscriptBlock::plain("\n".into()));
            }
        }
        if first && (done || !blocks.is_empty()) {
            let _ = updates.send(ShellUpdate::replace_history(blocks));
            first = false;
        } else {
            for block in blocks {
                let _ = updates.send(ShellUpdate::append_history_block(block));
            }
        }
        if done || updates.is_closed() {
            break;
        }
        if !first {
            let _ = updates.send(ShellUpdate::HistoryBatchReady);
        }
        tokio::task::yield_now().await;
    }
}

/// Send a raw replay fragment to an explicitly supplied terminal writer.
/// A failed stream never prevents the next visible history item from rendering.
pub fn write_raw(writer: &mut impl std::io::Write, text: &str) {
    if text.is_empty() {
        return;
    }
    if let Err(error) = writer
        .write_all(text.as_bytes())
        .and_then(|_| writer.flush())
    {
        let sink = get_cli_projection()
            .and_then(|p| p.try_lock().and_then(|state| state.diagnostics.clone()));
        if let Some(sink) = sink {
            sink.record(
                "debug",
                "ui.replay.raw_write_failed",
                "Replay raw output failed",
                json!({"error":error.to_string(),"error_type":"OSError"})
                    .as_object()
                    .unwrap(),
            );
        }
    }
}
