//! Compact tool summaries and task rows, separate from transcript persistence.
use super::{
    super::{
        configuration::i18n::{format_duration, plural},
        formatting::format_tokens,
        text_layout::clip_visible,
    },
    renderer_primitives::{tool_summary_prefix, Lines},
    tool_read_model::{format_path_for_title, relative_display_path, tool_title_arg},
    working_view::{cfg, limit, strong, style, tr, tr_args},
};
use crate::{
    application::workspace_context::resolve_path,
    core::{
        model_mapper::{json_dumps, truthy, value_text},
        models::{
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
        },
        ports::tokens::TokenCounter,
    },
};
use ratatui::{
    style::{Modifier, Style},
    text::{Line, Span},
};
use regex::Regex;
use serde_json::{json, Value};
use std::sync::LazyLock;

/// Ratatui spans carry styling; shells supporting OSC-8 may also consume the URI.
pub fn file_link_style(path: &str, base: Style) -> (Style, Option<String>) {
    let definition = cfg(if path.is_empty() {
        "styles.strong"
    } else {
        "styles.file_link"
    });
    let decorations = if definition.is_empty() {
        let underline = if path.is_empty() {
            Modifier::empty()
        } else {
            Modifier::UNDERLINED
        };
        Style::default().add_modifier(Modifier::BOLD | underline)
    } else {
        super::markdown::rich_style(&definition)
    };
    let paint = decorations.patch(base);
    if path.is_empty() {
        return (paint, None);
    }
    let link = resolve_path(path, None)
        .ok()
        .and_then(|p| url::Url::from_file_path(p).ok())
        .map(String::from);
    (paint, link)
}
pub fn format_elapsed(elapsed: f64) -> String {
    if elapsed < 0.05 {
        String::new()
    } else {
        format!(" {}", format_duration(elapsed, true, false))
    }
}
pub fn format_tool_tokens(
    call: Option<&ToolCall>,
    result: &ToolResult,
    counter: &dyn TokenCounter,
) -> String {
    let empty = JsonMap::new();
    let args = call.map_or(&empty, |c| &c.args);
    let name = call.map_or(result.name.as_str(), |c| &c.tool_name);
    let output = result.model_output.as_deref().unwrap_or(&result.output);
    let input = || {
        format!(
            " {}{}",
            cfg("symbols.input_tokens"),
            format_tokens(counter.count(output, ""))
        )
    };
    let sent = || {
        format!(
            " {}{}",
            cfg("symbols.output_tokens"),
            format_tokens(counter.count(&json_dumps(&Value::Object(args.clone()), false), ""))
        )
    };
    match name {
        "read" | "grep" | "web_search" | "web_fetch" | "skill" => input(),
        "create_file" | "patch_file" => sent(),
        "docx" | "pptx" | "pdf" => match args.get("action").and_then(Value::as_str) {
            Some("inspect" | "extract" | "validate" | "measure" | "search") => input(),
            Some("render") if !args.contains_key("out") => input(),
            _ => sent(),
        },
        _ => format!("{}{}", input(), sent()),
    }
}
fn array(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn text(v: &Value) -> &str {
    v.as_str().unwrap_or_default()
}
fn or_name<'a>(value: &'a Value, other: &'a Value) -> &'a str {
    if truthy(value) {
        text(value)
    } else {
        text(other)
    }
}
pub fn tasks_preview(result: &ToolResult, expanded: bool) -> Lines {
    let jobs = result.data.get("shell_jobs").map_or(&[][..], array);
    let runs = result.data.get("subagent_runs").map_or(&[][..], array);
    let sep = cfg("symbols.separator");
    let summary = if jobs.is_empty() && runs.is_empty() {
        tr("tasks.no_matches")
    } else {
        format!(
            "{}{sep}{}",
            tr_args("tasks.shell_jobs", json!({"n":jobs.len()})),
            tr_args("tasks.subagent_runs", json!({"n":runs.len()}))
        )
    };
    let prefix = tool_summary_prefix(
        &cfg("symbols.summary_prefix"),
        limit("spacing.tool_summary_indent", 4),
        limit("spacing.tool_summary_gap", 1),
    );
    let mut rows = vec![Line::styled(format!("{prefix}{summary}"), style("info"))];
    let duration =
        |item: &Value| format_duration(item["elapsed_seconds"].as_f64().unwrap_or(0.), true, false);
    for job in jobs {
        rows.push(Line::styled(
            format!(
                "      {}  [{}]  {}",
                text(&job["id"]),
                text(&job["status"]),
                duration(job)
            ),
            style("info"),
        ));
        rows.push(Line::styled(
            format!("        {}", text(&job["command"])),
            style("fg_primary"),
        ));
        if expanded {
            rows.push(Line::styled(
                format!(
                    "        {}: {}{sep}{}: {}{sep}{}: {}",
                    tr("tasks.cwd"),
                    text(&job["cwd"]),
                    tr("tasks.exit"),
                    value_text(&job["exit_code"]),
                    tr("tasks.cancel"),
                    value_text(&job["cancel_requested"])
                ),
                style("dim_text"),
            ));
            rows.extend(
                text(&job["output"])
                    .lines()
                    .map(|line| Line::raw(format!("        {line}"))),
            )
        }
    }
    for run in runs {
        rows.push(Line::styled(
            format!(
                "      {}  [{}]  {}",
                or_name(&run["name"], &run["id"]),
                text(&run["status"]),
                duration(run)
            ),
            style("info"),
        ));
        rows.push(Line::styled(
            format!("        ID: {}", text(&run["id"])),
            style("dim_text"),
        ));
        for phase in array(&run["phases"]) {
            rows.push(Line::styled(
                format!(
                    "        {}  [{}]",
                    text(&phase["name"]),
                    text(&phase["status"])
                ),
                strong("fg_primary"),
            ));
            for worker in array(&run["workers"]) {
                if !array(&phase["workers"]).contains(&worker["index"]) {
                    continue;
                }
                let label = or_name(&worker["label"], &worker["role"]);
                rows.push(Line::styled(
                    format!(
                        "          #{} {label}  [{}]  {}{sep}{}",
                        value_text(&worker["index"]),
                        text(&worker["status"]),
                        text(&worker["role"]),
                        text(&worker["model_label"])
                    ),
                    style("fg_primary"),
                ));
                if expanded {
                    let deps = worker
                        .get("depends_on")
                        .map(value_text)
                        .unwrap_or_else(|| "[]".into());
                    rows.push(Line::styled(
                        format!(
                            "            {}: {deps}{sep}{}: {}{sep}{}: {}",
                            tr("tasks.dependencies"),
                            tr("tasks.iteration"),
                            value_text(&worker["iteration"]),
                            tr("tasks.cancel"),
                            value_text(&worker["cancel_requested"])
                        ),
                        style("dim_text"),
                    ));
                    rows.push(Line::raw(format!(
                        "            {}",
                        text(&worker["prompt"])
                    )));
                    for call in array(&worker["calls"]) {
                        let state = if call["finished_at"].is_null() {
                            "running"
                        } else {
                            text(&call["result"]["status"])
                        };
                        rows.push(Line::raw(format!(
                            "            {}  [{state}]  {}",
                            text(&call["call"]["tool_name"]),
                            text(&call["call"]["command"])
                        )))
                    }
                    rows.extend(
                        text(&worker["output"])
                            .lines()
                            .map(|line| Line::raw(format!("            {line}"))),
                    );
                }
            }
        }
    }
    if !expanded && rows.len() > 9 {
        let hidden = rows.len() - 9;
        rows.truncate(9);
        rows.push(Line::styled(
            format!(
                "      {}{sep}Ctrl+O",
                tr_args("tasks.more_rows", json!({"n":hidden}))
            ),
            style("dim_text"),
        ));
    }
    rows
}
pub fn compact_title_text(
    name: &str,
    args: &JsonMap,
    workdir: &str,
    display: (String, Style),
    expanded: bool,
    status: Option<(&str, Style)>,
    lead: &str,
) -> Line<'static> {
    let (mut label, color) = display;
    let background = name == "shell" && args.get("background") == Some(&Value::Bool(true));
    let without_icon = |s: &str| s.split_once(' ').map_or(s, |(_, tail)| tail).to_owned();
    if background {
        label = without_icon(&label)
    }
    if matches!(name, "docx" | "pptx" | "pdf") {
        let action = args.get("action").map(value_text).unwrap_or_default();
        for word in action.split_whitespace() {
            label.push(' ');
            let mut chars = word.chars();
            if let Some(start) = chars.next() {
                label.extend(start.to_uppercase());
                label.push_str(&chars.as_str().to_lowercase())
            }
        }
    }
    if !lead.is_empty() {
        label = format!("{lead} {}", without_icon(&label))
    }
    let mut line = Line::default();
    if background {
        line.push_span(Span::styled(
            format!("{} ", cfg("symbols.hourglass")),
            style("dim_text"),
        ))
    }
    let raw = args
        .get("path")
        .filter(|p| truthy(p))
        .or_else(|| {
            if name == "read" {
                args.get("paths")
            } else {
                None
            }
        })
        .unwrap_or(&Value::Null);
    let path = format_path_for_title(raw, workdir, |n, a, b| {
        plural(n as i128, &[a, b]).unwrap_or(b).to_owned()
    });
    let mut arg = path.clone();
    if name == "read" {
        if let Some(n) = args.get("_combined_read_count").filter(|v| truthy(v)) {
            arg = if expanded {
                format!("{} files", value_text(n))
            } else {
                String::new()
            };
        }
    }
    let searches = args.get("queries").map_or(0, |v| array(v).len());
    let grouped = name == "web_search" && searches > 1;
    if grouped {
        arg = if expanded {
            format!("{searches} queries")
        } else {
            String::new()
        }
    }
    if name == "grep" {
        if let Some(pattern) = args.get("pattern").filter(|v| truthy(v)) {
            arg = value_text(pattern).chars().take(60).collect();
            if !path.is_empty() {
                arg.push_str(" -> ");
                arg.push_str(&path)
            }
        }
    }
    if arg.is_empty() && !grouped {
        if let Some(value) = tool_title_arg(name).and_then(|key| args.get(key)) {
            if let Some(values) = value.as_array() {
                arg = values
                    .iter()
                    .take(3)
                    .map(|v| value_text(v).chars().take(60).collect::<String>())
                    .collect::<Vec<_>>()
                    .join(", ");
                if values.len() > 3 {
                    arg.push_str(", …")
                }
            } else if truthy(value) {
                arg = value_text(value).chars().take(120).collect()
            }
        }
    }
    if arg.is_empty() && name == "shell" {
        arg = args.get("command").map(value_text).unwrap_or_default()
    }
    let bold = color.add_modifier(Modifier::BOLD);
    if arg.is_empty() {
        line.push_span(Span::styled(label, bold))
    } else {
        let mut paint = style("dim_text");
        if !path.is_empty() && name != "grep" {
            if let Some(link) = raw
                .as_str()
                .or_else(|| (name == "read").then_some(path.as_str()))
            {
                paint = file_link_style(link, paint).0
            }
        }
        line.push_span(Span::styled(format!("{label}("), bold));
        line.push_span(Span::styled(arg, paint));
        line.push_span(Span::styled(")", bold))
    }
    if let Some((icon, paint)) = status.filter(|(icon, _)| !icon.is_empty()) {
        line.push_span(Span::raw("  "));
        line.push_span(Span::styled(icon.to_owned(), paint))
    }
    line
}
pub fn compact_summary_line(
    name: &str,
    args: &JsonMap,
    result: Option<&ToolResult>,
    cmd: &str,
    workdir: &str,
) -> String {
    let width = limit("limits.tool_summary_output_width", 120);
    let output = result.map(|r| r.output.trim()).unwrap_or_default();
    let first = || clip_visible(output.split('\n').next().unwrap_or_default(), width, "…");
    if result.is_some_and(|r| r.status != "ok") {
        let error = clip_visible(
            output.split('\n').next().unwrap_or_default(),
            limit("limits.tool_summary_error_width", 120),
            "…",
        );
        return if error.is_empty() {
            tr("compact.error")
        } else {
            error
        };
    }
    match name {
        "subagent" => args
            .get("label")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned(),
        "web_search" | "web_fetch" => {
            let Some(result) = result else {
                return String::new();
            };
            if let Some(items) = result.data.get("results").and_then(Value::as_array) {
                return tr_args("compact.results_n", json!({"n":items.len()}));
            }
            result
                .data
                .get("urls")
                .and_then(Value::as_array)
                .and_then(|v| v.first())
                .map(|url| {
                    clip_visible(
                        &value_text(url),
                        limit("limits.tool_summary_url_width", 100),
                        "…",
                    )
                })
                .unwrap_or_default()
        }
        "read" => {
            let Some(result) = result else {
                return String::new();
            };
            let Some(path) = result.data.get("path").filter(|p| truthy(p)) else {
                return String::new();
            };
            let Some(count) = result.data.get("line_count").filter(|n| !n.is_null()) else {
                return String::new();
            };
            let prefix = format!(
                "{}{}",
                relative_display_path(&value_text(path), workdir),
                cfg("symbols.separator")
            );
            if truthy(count) {
                for effect in result.effects.iter().filter(|e| e.kind == "read") {
                    if let Some((start, end)) = effect.start.zip(effect.end) {
                        return prefix
                            + &tr_args("compact.line_range", json!({"start":start,"end":end}));
                    }
                }
            }
            prefix + &tr_args("compact.lines_n", json!({"n":count}))
        }
        "docx" => {
            let action = args
                .get("action")
                .map(value_text)
                .unwrap_or_default()
                .to_lowercase();
            match action.as_str() {
                "inspect" => match args.get("target") {
                    Some(Value::Array(list)) => {
                        tr_args("compact.blocks_n", json!({"n":list.len()}))
                    }
                    Some(value) if !value.is_null() => {
                        tr_args("compact.block_id", json!({"id":value}))
                    }
                    _ => tr("compact.document_metadata"),
                },
                "help" => args
                    .get("topic")
                    .filter(|v| truthy(v))
                    .map(value_text)
                    .unwrap_or_else(|| tr("compact.blocks_label")),
                _ if !output.is_empty() => first(),
                "create" | "edit" => {
                    let (key, label) = if action == "create" {
                        ("blocks", "compact.blocks_n")
                    } else {
                        ("ops", "compact.ops_n")
                    };
                    args.get(key)
                        .and_then(Value::as_array)
                        .map(|v| tr_args(label, json!({"n":v.len()})))
                        .unwrap_or_default()
                }
                _ => String::new(),
            }
        }
        "create_file" => {
            if result.is_none() {
                return String::new();
            }
            static COUNT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(\d+)\s+lines").unwrap());
            let count = args
                .get("content")
                .and_then(Value::as_str)
                .map(|s| s.matches('\n').count() + usize::from(!s.is_empty() && !s.ends_with('\n')))
                .or_else(|| COUNT.captures(output).and_then(|m| m[1].parse().ok()));
            count
                .map(|n| tr_args("compact.lines_n", json!({"n":n})))
                .unwrap_or_default()
        }
        "shell" => clip_visible(cmd.split('\n').next().unwrap_or_default(), width, "…"),
        "patch_file" => output
            .lines()
            .map(str::trim)
            .find(|line| line.starts_with(['✓', '⚠', '✗']) || line.to_lowercase().contains("patch"))
            .map(|s| clip_visible(s, width, "…"))
            .unwrap_or_else(first),
        _ => first(),
    }
}
