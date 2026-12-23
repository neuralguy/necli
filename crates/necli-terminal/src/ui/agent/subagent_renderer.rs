//! Render task activity and cache independently stable iterations.
use super::{
    super::{
        configuration::{
            i18n::format_duration,
            legacy_read::{current_ui_settings, ui_for_render},
        },
        text_layout::{clip_visible, visible_width, wrap_visible},
    },
    subagent_read_model::{SubagentBuffer, ToolEvent},
    tool_read_model::tool_title_arg,
    working_view::{cfg, limit, strong, style, tr, tr_args},
};
use crate::{
    core::{
        model_mapper::{value_text, truthy},
        models::{primitives::JsonMap, tools::ToolCall, usage::int_value},
    },
    interfaces::shared::formatting::format_tokens,
};
use ratatui::{
    style::Style,
    text::{Line, Span},
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, HashMap},
    sync::Arc,
};
fn tool_info(name: &str) -> (String, String) {
    let info = ui_for_render().tool(name, "").unwrap_or_default();
    (
        info.get("label")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or(name)
            .to_owned(),
        info.get("emoji")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned(),
    )
}
pub fn tool_activity(call: &ToolCall) -> (String, String) {
    let args = &call.args;
    let mut hint = call.command.clone();
    let present = |name: &str| args.get(name).filter(|v| truthy(v));
    match call.tool_name.as_str() {
        "read" => {
            let start = present("offset")
                .map_or(Some(0), int_value)
                .and_then(|n| n.checked_add(1));
            let count = present("limit").map_or(Some(1000), int_value);
            let path = args.get("path").map(value_text).unwrap_or(hint);
            hint = match start.zip(count) {
                Some((a, n)) => format!("{path}:{a}-{}", a as i128 + n as i128 - 1),
                None => path,
            };
        }
        "grep" => {
            let path = present("path").map(value_text).unwrap_or_else(|| ".".into());
            let pattern = match present("pattern").or_else(|| present("include")) {
                Some(Value::Array(v)) => v.iter().map(value_text).collect::<Vec<_>>().join(", "),
                Some(v) => value_text(v),
                None => String::new(),
            };
            hint = format!("{pattern} -> {path}");
        }
        "shell" => {
            let command = present("command").map(value_text).unwrap_or(hint);
            hint = command.lines().next().unwrap_or_default().into();
        }
        _ => {
            let value = args
                .get("path")
                .filter(|v| !v.is_null())
                .or_else(|| args.get("paths").filter(|v| !v.is_null()))
                .or_else(|| tool_title_arg(&call.tool_name).and_then(|k| args.get(k)));
            match value {
                Some(Value::Array(items)) => {
                    let width = limit("limits.subagent_hint_item_width", 48);
                    hint = items
                        .iter()
                        .take(3)
                        .map(|v| clip_visible(&value_text(v.get("path").unwrap_or(v)), width, "…"))
                        .collect::<Vec<_>>()
                        .join(", ");
                    if items.len() > 3 {
                        hint.push_str(", …")
                    }
                }
                Some(v) if truthy(v) => {
                    hint = clip_visible(&value_text(v), limit("limits.subagent_hint_width", 90), "…")
                }
                _ => {}
            }
        }
    }
    (hint, tool_info(&call.tool_name).1)
}
fn glyph(status: &str) -> (String, Style) {
    match status {
        "done" => (cfg("subagent.done_emoji"), strong("success")),
        "error" => (cfg("subagent.error_emoji"), strong("error")),
        "waiting" => ("◷".into(), style("secondary")),
        _ => (cfg("symbols.pending"), style("secondary")),
    }
}
fn rendered_emoji(event: &ToolEvent) -> String {
    if event.emoji.is_empty() {
        tool_info(&event.tool_name).1
    } else {
        event.emoji.clone()
    }
}
fn short(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}
pub fn wrap_text(text: &str, width: usize) -> Vec<String> {
    text.split('\n')
        .flat_map(|line| wrap_visible(line, width))
        .collect()
}
pub fn argument_lines(_name: &str, args: &JsonMap) -> Vec<String> {
    serde_json::to_string_pretty(args)
        .unwrap_or_default()
        .lines()
        .map(str::to_owned)
        .collect()
}
type Lines = Vec<Line<'static>>;
type SectionCache = HashMap<Option<i64>, (Value, Lines)>;
type LayoutKey = (usize, usize, bool, usize, Value);
#[derive(Default)]
pub struct ExecutionLineCache {
    _layout_key: Option<LayoutKey>,
    _snapshot_key: Option<(u64, i64)>,
    _lines: Lines,
    _sections: SectionCache,
}
impl ExecutionLineCache {
    pub fn new() -> Self {
        Self::default()
    }
    #[doc(hidden)]
    pub fn cached_lines(&self) -> &[Line<'static>] {
        &self._lines
    }
    #[doc(hidden)]
    pub fn cached_iteration(&self, iteration: i64) -> Option<&[Line<'static>]> {
        self._sections
            .get(&Some(iteration))
            .map(|(_, lines)| lines.as_slice())
    }
    pub fn render(
        &mut self,
        buffer: &SubagentBuffer,
        width: usize,
        full: bool,
    ) -> Result<&[Line<'static>], String> {
        self.render_with(buffer, width, full, wrap_text, argument_lines)
    }
    pub fn render_with(
        &mut self,
        buffer: &SubagentBuffer,
        width: usize,
        full: bool,
        wrap: impl Fn(&str, usize) -> Vec<String>,
        args: impl Fn(&str, &JsonMap) -> Vec<String>,
    ) -> Result<&[Line<'static>], String> {
        let settings = current_ui_settings();
        let layout = (
            buffer as *const _ as usize,
            width,
            full,
            Arc::as_ptr(&settings) as *const () as usize,
            settings.get("appearance_revision", Value::Null),
        );
        if self._layout_key.as_ref() != Some(&layout) {
            self._layout_key = Some(layout);
            self._snapshot_key = None;
            self._sections.clear();
            self._lines.clear();
        }
        let snapshot = (buffer.revision, buffer.iteration);
        if self._snapshot_key != Some(snapshot) {
            let data = buffer.materialize()?;
            self._lines = execution_lines_with(&data, width, full, wrap, args, &mut self._sections);
            self._snapshot_key = Some(snapshot);
        }
        Ok(&self._lines)
    }
}
pub fn execution_lines(buffer: &SubagentBuffer, width: usize, full: bool) -> Result<Lines, String> {
    Ok(execution_lines_with(
        buffer.materialize()?.as_ref(),
        width,
        full,
        wrap_text,
        argument_lines,
        &mut HashMap::new(),
    ))
}
fn execution_lines_with(
    buffer: &SubagentBuffer,
    width: usize,
    full: bool,
    wrap: impl Fn(&str, usize) -> Vec<String>,
    args: impl Fn(&str, &JsonMap) -> Vec<String>,
    sections: &mut SectionCache,
) -> Lines {
    let width = width.max(20);
    let indent = limit("spacing.tool_task_indent", 2);
    let section = limit("spacing.tool_task_section_indent", 4);
    let detail_indent = limit("spacing.tool_task_detail_indent", 6);
    let pad =
        |s: &str, n: usize, paint: Style| Line::styled(format!("{}{s}", " ".repeat(n)), paint);
    let mut out = match sections.get(&None) {
        Some((k, lines)) if *k == buffer.prompt => lines.clone(),
        _ => {
            let mut lines = vec![Line::styled(tr("subagent.task_title"), strong("accent"))];
            let prompt = if buffer.prompt.trim().is_empty() {
                tr("subagent.empty_prompt")
            } else {
                buffer.prompt.trim().into()
            };
            lines.extend(
                wrap(&prompt, width)
                    .iter()
                    .map(|s| pad(s, indent, style("fg_primary"))),
            );
            sections.insert(None, (json!(buffer.prompt), lines.clone()));
            lines
        }
    };
    let mut grouped: BTreeMap<i64, (&str, Vec<&ToolEvent>)> = BTreeMap::new();
    for (&i, text) in &buffer.response_history {
        grouped.entry(i).or_default().0 = text.trim();
    }
    if !buffer.streaming_text.trim().is_empty() {
        grouped.entry(buffer.iteration).or_default().0 = buffer.streaming_text.trim();
    }
    for event in &buffer.tool_events {
        grouped.entry(event.iteration).or_default().1.push(event);
    }
    sections.retain(|i, _| i.is_none_or(|i| grouped.contains_key(&i)));
    let mut tools = HashMap::new();
    for (i, (response, events)) in grouped {
        let current = i == buffer.iteration;
        let signature = json!([
            response,
            current,
            events
                .iter()
                .map(|e| {
                    let mut key = json!([
                        e.tool_name,
                        e.status,
                        e.command,
                        e.elapsed,
                        e.emoji,
                        e.output
                    ]);
                    if full {
                        key.as_array_mut()
                            .unwrap()
                            .push(json!([e.full_output, e.arguments]));
                    }
                    key
                })
                .collect::<Vec<_>>()
        ]);
        if let Some((key, lines)) = sections.get(&Some(i)) {
            if *key == signature {
                out.extend(lines.iter().cloned());
                continue;
            }
        }
        let start = out.len();
        if !response.is_empty() {
            out.push(Line::default());
            if current {
                out.push(Line::styled(
                    tr("subagent.response_title"),
                    strong("accent"),
                ));
            }
            let paint = style(if current { "fg_primary" } else { "dim_text" });
            out.extend(
                wrap(response, width.saturating_sub(indent).max(12))
                    .iter()
                    .map(|s| pad(s, indent, paint)),
            );
        }
        for event in events {
            let (mark, mut paint) = glyph(&event.status);
            if !matches!(event.status.as_str(), "done" | "error") {
                paint = style("subagent")
            }
            let (label, emoji) = tools
                .entry(&event.tool_name)
                .or_insert_with(|| tool_info(&event.tool_name));
            let elapsed = format_duration(event.elapsed, true, false);
            if full {
                out.push(Line::default());
                let emoji = if event.emoji.is_empty() {
                    emoji.as_str()
                } else {
                    &event.emoji
                };
                out.push(pad(&format!("{mark} {emoji} {label}"), indent, paint));
                if !event.command.is_empty() {
                    out.extend(
                        wrap(&event.command, width.saturating_sub(section).max(12))
                            .iter()
                            .map(|s| pad(s, section, style("dim_text"))),
                    );
                }
                if let Some(arguments) = event.arguments.as_ref().filter(|a| !a.is_empty()) {
                    let lines = args(&event.tool_name, arguments);
                    if !lines.is_empty() {
                        out.push(pad(
                            &tr("subagent.arguments_title"),
                            section,
                            strong("accent"),
                        ));
                        out.extend(
                            lines
                                .iter()
                                .map(|s| pad(s, detail_indent, style("dim_text"))),
                        );
                    }
                }
                if !event.full_output.is_empty() {
                    out.push(pad(&tr("subagent.output_title"), section, strong("accent")));
                    out.extend(
                        wrap(
                            &event.full_output,
                            width.saturating_sub(detail_indent).max(12),
                        )
                        .iter()
                        .map(|s| pad(s, detail_indent, style("fg_primary"))),
                    );
                }
                if event.status != "running" {
                    out.push(pad(&elapsed, section, style("secondary")))
                }
                continue;
            }
            let mut detail = short(&event.command);
            if event.status == "error" && !event.output.trim().is_empty() {
                if !detail.is_empty() {
                    detail.push_str(" — ")
                }
                detail.push_str(&short(&event.output));
            }
            let time = if event.status == "running" {
                String::new()
            } else {
                format!("  {elapsed}")
            };
            let mut line = format!("  {mark} {} {label}", event.emoji);
            let mut budget = width.saturating_sub(visible_width(&line) + visible_width(&time) + 2);
            let scan = matches!(event.tool_name.as_str(), "read" | "grep");
            if scan && !detail.is_empty() && budget < 8 {
                budget = 0;
            }
            let detail_lines = if scan && !detail.is_empty() {
                wrap(&detail, budget.max(8))
            } else {
                vec![detail.clone()]
            };
            if !detail.is_empty() && budget >= 4 {
                line.push_str("  ");
                line.push_str(&clip_visible(
                    detail_lines.first().map_or("", String::as_str),
                    budget,
                    "…",
                ));
            }
            line.push_str(&time);
            out.push(Line::styled(clip_visible(&line, width, "…"), paint));
            if scan {
                let remaining = if budget < 4 {
                    wrap(&detail, width.saturating_sub(section).max(8))
                } else {
                    detail_lines.into_iter().skip(1).collect()
                };
                out.extend(remaining.iter().map(|s| pad(s, section, style("dim_text"))));
            }
        }
        sections.insert(Some(i), (signature, out[start..].to_vec()));
    }
    if let Some(error) = buffer.error.as_ref().filter(|s| !s.is_empty()) {
        out.push(Line::default());
        out.extend(wrap(error, width).into_iter().map(|s| {
            Line::styled(
                tr_args("subagent.error_label", json!({"detail":s})),
                style("error"),
            )
        }));
    }
    if out.len() <= 2 {
        out.push(Line::styled(
            format!("  {}", tr("subagent.no_output")),
            style("secondary"),
        ))
    }
    out
}

pub struct SubagentRenderer<'a> {
    pub buffer: &'a SubagentBuffer,
}
impl<'a> SubagentRenderer<'a> {
    pub fn new(buffer: &'a SubagentBuffer) -> Self {
        Self { buffer }
    }
    pub fn status_glyph(&self) -> (String, Style) {
        glyph(&self.buffer.status)
    }
    pub fn state_label(&self) -> String {
        tr(match self.buffer.status.as_str() {
            "waiting" => "subagent.waiting",
            "queued" => "subagent.queued",
            "done" => "subagent.done_label",
            "error" => "common.error",
            "stopping" => "subagent.stopping",
            _ => "subagent.running",
        })
    }
    pub fn token_metrics(&self) -> String {
        let b = self.buffer;
        format!(
            "{}{} {}{} {}{}",
            cfg("symbols.cache_tokens"),
            format_tokens(b.cache_read_tokens),
            cfg("symbols.input_tokens"),
            format_tokens(b.input_tokens - b.cache_read_tokens),
            cfg("symbols.output_tokens"),
            format_tokens(b.output_tokens)
        )
    }
    pub fn name(&self) -> String {
        if self.buffer.label.is_empty() {
            tr_args("subagent.short_n", json!({"n":self.buffer.index+1}))
        } else {
            self.buffer.label.clone()
        }
    }
    pub fn head_left(&self) -> Line<'static> {
        let b = self.buffer;
        let (glyph, paint) = self.status_glyph();
        let mut line = Line::styled(format!("{glyph} {}", self.name()), paint);
        let sep = cfg("symbols.separator");
        for v in [&b.phase, &b.preset, &b.model_label] {
            if !v.is_empty() {
                line.push_span(Span::styled(format!("{sep}{v}"), style("secondary")))
            }
        }
        if !b.depends_on.is_empty() {
            let deps = b
                .depends_on
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
                .join(",");
            line.push_span(Span::styled(
                format!("{sep}{} {deps}", cfg("symbols.dependency")),
                style("secondary"),
            ));
        }
        line
    }
    pub fn action_line(&self) -> Line<'static> {
        let b = self.buffer;
        let mut paint = style("secondary");
        let text = match b.status.as_str() {
            "done" => {
                let mut text = tr_args("subagent.iterations_count", json!({"n":b.iteration}));
                if b.files_changed != 0 {
                    text.push_str(&cfg("symbols.separator"));
                    text.push_str(&tr_args(
                        "subagent.files_count",
                        json!({"n":b.files_changed}),
                    ))
                }
                text
            }
            "error" => {
                paint = style("error");
                let detail = b
                    .error
                    .clone()
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| tr("common.error"));
                tr_args(
                    "subagent.error_state",
                    json!({"detail":clip_visible(&detail,limit("limits.subagent_error_width",80),"…")}),
                )
            }
            "streaming" => tr_args(
                "subagent.streaming_state",
                json!({"i":b.iteration+1,"n":b.streaming_text.matches('\n').count()+1}),
            ),
            "tools" if b.tool_events.last().is_some_and(|e| e.status == "running") => {
                let e = b.tool_events.last().unwrap();
                paint = style("subagent");
                tr_args(
                    "subagent.tool_state",
                    json!({"i":b.iteration+1,"icon":rendered_emoji(e),"tool":e.tool_name,"command":clip_visible(&e.command,limit("limits.subagent_command_width",80),"…")}),
                )
            }
            "waiting" | "queued" => self.state_label(),
            _ => tr("subagent.starting"),
        };
        Line::styled(text, paint)
    }
    pub fn emoji_trail(&self, budget: usize) -> Line<'static> {
        let events = &self.buffer.tool_events;
        let start = events.len().saturating_sub(budget / 3);
        let mut text = Line::default();
        if start > 0 {
            text.push_span(Span::styled(
                format!("{} ", cfg("symbols.ellipsis")),
                style("secondary"),
            ))
        }
        for e in &events[start..] {
            let (g, paint) = glyph(&e.status);
            text.push_span(Span::styled(format!("{g}{} ", rendered_emoji(e)), paint))
        }
        text
    }
    fn right_align(left: &str, right: &str, width: usize, paint: Style) -> Line<'static> {
        let left = clip_visible(
            left,
            width.saturating_sub(visible_width(right) + 1).max(4),
            "…",
        );
        let padding = width
            .saturating_sub(visible_width(&left) + visible_width(right))
            .max(1);
        Line::styled(
            clip_visible(&format!("{left}{}{right}", " ".repeat(padding)), width, "…"),
            paint,
        )
    }
    pub fn render_block(&self, width: usize) -> Lines {
        let b = self.buffer;
        let right = format!(
            "{} tok{}{}",
            format_tokens(b.total_tokens),
            cfg("symbols.separator"),
            format_duration(b.elapsed(), false, false)
        );
        let mut lines = vec![Self::right_align(
            &self.head_left().to_string(),
            &right,
            width,
            self.status_glyph().1,
        )];
        let n = limit("subagent.prompt_lines", 2).max(1);
        let budget = width.saturating_sub(2);
        lines.extend(wrap_text(b.prompt.trim(), budget).iter().take(n).map(|s| {
            Line::styled(
                format!("  {}", clip_visible(s, budget, "…")),
                style("secondary"),
            )
        }));
        let action = format!("  {}", self.action_line());
        let trail = self.emoji_trail(width.saturating_sub(visible_width(&action) + 1));
        lines.push(if trail.width() > 0 {
            Self::right_align(&action, &trail.to_string(), width, style("secondary"))
        } else {
            Line::raw(action)
        });
        lines
    }
    pub fn render_agent_row(&self, width: usize) -> Line<'static> {
        let (g, paint) = self.status_glyph();
        let b = self.buffer;
        let sep = cfg("symbols.separator");
        let mut left = format!("{g} {}", self.name());
        if !b.role.is_empty() {
            left.push_str(&format!("{sep}{}", b.role))
        }
        if !b.model_label.is_empty() {
            left.push_str(&format!("  {}", b.model_label))
        }
        let mut right = format!("{} tok", format_tokens(b.total_tokens));
        if b.tool_calls != 0 {
            right.push_str(&format!(
                "{sep}{}{}",
                b.tool_calls,
                cfg("subagent.tools_emoji")
            ))
        }
        right.push_str(&format!(
            "{sep}{}",
            format_duration(b.elapsed(), false, false)
        ));
        Self::right_align(&left, &right, width, paint)
    }
}
