use crate::{
    application::{providers::service::ProviderService, splitlines},
    core::{
        model_mapper::{json_dumps, truthy, value_text},
        models::{
            agent::ModelSelection,
            planning::{Plan, StepStatus},
            providers::{ProviderCommand, ProviderView},
            tools::{ToolCall, ToolResult},
        },
        ports::{settings::SettingsPort, tokens::TokenCounter},
    },
    interfaces::shared::{
        formatting::format_tokens,
        localization::{t, Localization, DEFAULT_LANGUAGE},
    },
};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::collections::HashSet;

const _MAX_OUTPUT: usize = 1500;
pub(crate) fn tr(l: Option<&Localization<'_>>, key: &str, args: Value) -> String {
    let args = args.as_object().expect("translation parameters");
    l.map_or_else(|| t(key, DEFAULT_LANGUAGE, args), |l| l.t(key, args))
        .unwrap_or_else(|_| key.into())
}
pub fn tool_emoji(tool_name: &str, call: Option<&ToolCall>) -> &'static str {
    if tool_name == "shell"
        && call.is_some_and(|c| c.args.get("background") == Some(&Value::Bool(true)))
    {
        return "⏳";
    }
    if tool_name
        .strip_prefix("mcp__")
        .is_some_and(|n| n.contains("__"))
    {
        return "🔌";
    }
    match tool_name {
        "compress_history" => "🗜️",
        "poll" => "📊",
        "shell" => "💻",
        "read" => "📖",
        "grep" => "🔍",
        "patch_file" => "✏️",
        "create_file" => "📄",
        "web_search" | "web_fetch" => "🌐",
        "subagent" => "🤖",
        "tasks" => "📋",
        "plan" => "🗺️",
        "skill" => "✨",
        "docx" | "pptx" | "pdf" => "📝",
        "telegram_send" => "📩",
        "expand_tool_result" => "⤢",
        _ => "●",
    }
}
pub fn line_stats(result: &ToolResult, l: Option<&Localization<'_>>) -> String {
    let mut parts = vec![];
    for (key, icon) in [
        ("added_lines", "+"),
        ("removed_lines", "-"),
        ("changed_lines", "~"),
    ] {
        let v = result.data.get(key).unwrap_or(&Value::Null);
        if truthy(v) {
            parts.push(format!("{icon}{}", value_text(v)))
        } else if key == "changed_lines" && v.is_null() {
            if let Some(changes) = result.patch_changes.as_ref().filter(|x| !x.is_empty()) {
                parts.push(format!("~{}", changes.len()))
            }
        }
    }
    if !parts.is_empty() {
        return format!(" · {}", parts.join(" "));
    }
    if let Some(count) = result.data.get("line_count").filter(|c| !c.is_null()) {
        return format!(" · {}", tr(l, "tgm.tool_lines", json!({"count":count})));
    }
    String::new()
}
pub fn trunc(text: &str, limit: usize, l: Option<&Localization<'_>>) -> String {
    let len = text.chars().count();
    if len <= limit {
        return text.into();
    }
    let head = limit / 2;
    let tail = limit.saturating_sub(head + 20);
    let marker = tr(l, "tgm.truncated", json!({"count":len-limit}));
    format!(
        "{}\n…({marker})…\n{}",
        text.chars().take(head).collect::<String>(),
        text.chars().skip(len - tail).collect::<String>()
    )
}
pub fn html_escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
#[derive(Clone, Copy, Debug, Default)]
pub struct Failure<'a> {
    pub detail: &'a str,
    pub status: Option<u16>,
    pub timeout: bool,
    pub transport: bool,
}
impl<'a> From<&'a str> for Failure<'a> {
    fn from(detail: &'a str) -> Self {
        Self {
            detail,
            ..Default::default()
        }
    }
}
impl<'a> From<&'a reqwest::Error> for Failure<'a> {
    fn from(error: &'a reqwest::Error) -> Self {
        Self {
            status: error.status().map(|s| s.as_u16()),
            timeout: error.is_timeout(),
            transport: error.is_connect() || error.is_request() || error.is_body(),
            ..Default::default()
        }
    }
}
/// Map known failures to localized messages; never forward raw provider details.
pub fn format_turn_failure(
    error: Failure<'_>,
    l: &Localization<'_>,
    model_request: bool,
) -> String {
    let detail = error.detail.to_lowercase();
    let status = error.status.or_else(|| {
        ["api error ", "http error ", "http "].iter().find_map(|m| {
            let tail = detail.split_once(m)?.1.as_bytes();
            let digits = tail.get(..tail.len().min(3))?;
            digits
                .iter()
                .all(u8::is_ascii_digit)
                .then(|| std::str::from_utf8(digits).ok()?.parse().ok())
                .flatten()
        })
    });
    let key = match status {
        _ if status == Some(402) || detail.contains("insufficient_quota") => {
            "tgm.model_quota_exhausted"
        }
        Some(429) => "tgm.model_rate_limited",
        Some(401 | 403) => "tgm.model_auth_failed",
        _ if matches!(status, Some(408 | 504 | 524)) || error.timeout => "tgm.model_timed_out",
        Some(500..=599) => "tgm.model_unavailable",
        _ if error.transport => "tgm.model_connection_failed",
        Some(400..=499) => return tr(Some(l), "tgm.model_rejected", json!({"status":status})),
        _ if model_request => "tgm.model_failed",
        _ => "tgm.turn_failed",
    };
    tr(Some(l), key, json!({}))
}
pub fn task_status_header(text: &str) -> String {
    let title = html_escape(
        &text
            .chars()
            .take(200)
            .collect::<String>()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" "),
    );
    format!("📨 <i>{title}</i>")
}
fn first(text: &str) -> &str {
    text.split('\n').next().unwrap_or("")
}
pub fn _summarize_call_args(call: &ToolCall, l: Option<&Localization<'_>>) -> String {
    let args = &call.args;
    let arg = |k: &str, d: &str| {
        args.get(k)
            .map(|v| first(&value_text(v)).to_string())
            .unwrap_or_else(|| d.into())
    };
    match call.tool_name.as_str() {
        "read" | "patch_file" => return arg("path", ""),
        "telegram_send" => {
            return args
                .get("files")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(|f| f["path"].as_str().filter(|s| !s.is_empty()))
                .map(|s| splitlines(s).join(" "))
                .collect::<Vec<_>>()
                .join(", ")
        }
        "shell" => return arg("command", ""),
        "web_search" => {
            return args
                .get("queries")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .map(|s| s.split_whitespace().collect::<Vec<_>>().join(" "))
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(", ")
        }
        "grep" => {
            let path = arg("path", ".");
            return if args.get("pattern").is_some_and(truthy) {
                format!("{} ➡️ {path}", arg("pattern", ""))
            } else {
                path
            };
        }
        _ => {}
    }
    let mut parts = vec![];
    for key in [
        "path", "command", "pattern", "query", "name", "goal", "label",
    ] {
        let Some(v) = args.get(key) else { continue };
        if v.is_null() || v.as_str() == Some("") || v.as_array().is_some_and(Vec::is_empty) {
            continue;
        }
        let value = if let Some(a) = v.as_array() {
            tr(l, "tgm.tool_items", json!({"count":a.len()}))
        } else {
            arg(key, "")
        };
        parts.push(format!("{key}={value}"));
        if parts.len() >= 2 {
            break;
        }
    }
    parts.join(", ")
}
pub fn task_tool_entry(
    call: Option<&ToolCall>,
    result: &ToolResult,
    l: Option<&Localization<'_>>,
) -> String {
    let emoji = tool_emoji(&result.name, call);
    let details = match result.name.as_str() {
        "compress_history" => match (
            result
                .data
                .get("context_tokens_before")
                .and_then(Value::as_i64),
            result
                .data
                .get("context_tokens_after")
                .and_then(Value::as_i64),
        ) {
            (Some(before), Some(after)) if result.status == "ok" && before > 0 && after >= 0 => {
                let percent = ((after - before) as f64 * 100. / before as f64).round() as i64;
                let change = if percent > 0 {
                    format!("+{percent}")
                } else {
                    percent.to_string()
                };
                format!(
                    "{} → {} ({change}%)",
                    format_tokens(before),
                    format_tokens(after)
                )
            }
            _ => tr(l, "tgm.tool_compress_history", json!({})),
        },
        "tasks" => {
            let arg = |key: &str| call.and_then(|c| c.args.get(key));
            let mut target = match arg("id").and_then(Value::as_str) {
                None => tr(l, "tgm.tool_tasks", json!({})),
                Some(id) => {
                    let mut target = id.to_owned();
                    for (key, kind, field) in [
                        ("shell_jobs", "tgm.tool_job", "command"),
                        ("subagent_runs", "tgm.tool_run", "name"),
                    ] {
                        let Some(item) = result.data.get(key).and_then(|items| items.get(0)) else {
                            continue;
                        };
                        target = format!("{} {id}", tr(l, kind, json!({})));
                        if let Some(index) = arg("worker_index").and_then(Value::as_u64) {
                            target.push_str(&format!(" #{index}"));
                        }
                        if let Some(name) =
                            item[field].as_str().map(first).filter(|s| !s.is_empty())
                        {
                            target.push_str(" · ");
                            target.push_str(name);
                        }
                        break;
                    }
                    target
                }
            };
            if arg("action").and_then(Value::as_str) == Some("cancel") {
                target = format!("{}: {target}", tr(l, "tgm.tool_cancel", json!({})));
            }
            target
        }
        "plan" => first(&result.output).into(),
        _ => call.map(|c| _summarize_call_args(c, l)).unwrap_or_default(),
    };
    let stats = if result.status == "ok" {
        line_stats(result, l)
    } else {
        " ✗".into()
    };
    if !details.is_empty() {
        format!("{emoji} {}", trunc(&format!("{details}{stats}"), 120, l))
    } else if !stats.is_empty() {
        format!("{emoji} {}", trunc(stats.trim(), 120, None))
    } else {
        emoji.into()
    }
}
#[test]
fn tasks_journal_identifies_inspected_and_cancelled_work() {
    let entry = |args: Value, data: Value, status: &str| {
        let call = ToolCall {
            tool_name: "tasks".into(),
            args: args.as_object().unwrap().clone(),
            ..Default::default()
        };
        let result = ToolResult {
            name: "tasks".into(),
            status: status.into(),
            data: data.as_object().unwrap().clone(),
            ..Default::default()
        };
        task_tool_entry(Some(&call), &result, None)
    };
    let jobs = json!({"shell_jobs":[{"command":"cargo build\nmore"}],"subagent_runs":[]});
    let runs = json!({"shell_jobs":[],"subagent_runs":[{"name":"inspect parser"}]});
    assert_eq!(
        entry(json!({}), jobs.clone(), "ok"),
        "📋 Tasks and subagents"
    );
    assert_eq!(
        entry(json!({"id":"bg-216"}), jobs, "ok"),
        "📋 Task bg-216 · cargo build"
    );
    assert_eq!(
        entry(json!({"id":"r1"}), runs.clone(), "ok"),
        "📋 Subagent r1 · inspect parser"
    );
    assert_eq!(
        entry(
            json!({"id":"r1","action":"cancel","worker_index":2}),
            runs,
            "ok"
        ),
        "📋 Cancel: Subagent r1 #2 · inspect parser"
    );
    assert_eq!(
        entry(json!({"id":"missing"}), json!({}), "error"),
        "📋 missing ✗"
    );
}

pub fn _quota_countdown(seconds: f64, l: &Localization<'_>) -> String {
    let minutes = (seconds / 60.).ceil().max(0.) as u64;
    let mut parts = vec![];
    for (n, key) in [
        (minutes / 1440, "tgm.quota_unit_d"),
        (minutes / 60 % 24, "time.unit_h"),
        (minutes % 60, "time.unit_m"),
    ] {
        if n > 0 || key == "time.unit_m" && parts.is_empty() {
            parts.push(format!("{n}{}", tr(Some(l), key, json!({}))))
        }
    }
    parts.join(" ")
}
fn general(v: &Value) -> String {
    let Some(value) = v.as_f64() else {
        return value_text(v);
    };
    if value == 0. {
        return if value.is_sign_negative() { "-0" } else { "0" }.into();
    }
    let scientific = format!("{value:.5e}");
    let (mantissa, exponent) = scientific.split_once('e').unwrap();
    let e: i32 = exponent.parse().unwrap();
    if !(-4..6).contains(&e) {
        return format!(
            "{}e{e:+03}",
            mantissa.trim_end_matches('0').trim_end_matches('.')
        );
    }
    let fixed = format!("{:.*}", (5 - e) as usize, value);
    if fixed.contains('.') {
        fixed.trim_end_matches('0').trim_end_matches('.').into()
    } else {
        fixed
    }
}
pub fn format_provider_status(
    providers: &ProviderService,
    provider: Option<&ProviderView>,
    model: &ModelSelection,
    l: &Localization<'_>,
    routed_provider_id: &str,
    show_reset_times: bool,
    refresh_usage: bool,
) -> Result<String, String> {
    let Some(provider) = provider else {
        return Ok(String::new());
    };
    let mut usage_provider = provider.clone();
    let mut usage_id = model.provider_id.clone();
    let label = |key: &str| tr(Some(l), key, json!({}));
    if provider.descriptor.capabilities.composite {
        if let Some(router) = providers
            .routers()
            .into_iter()
            .find(|r| r.get("id").and_then(Value::as_str) == Some(model.model_id.as_str()))
        {
            let mut ids = vec![];
            let mut seen = HashSet::new();
            for id in router
                .get("routes")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(|r| r["provider_id"].as_str())
            {
                if seen.insert(id) {
                    ids.push(id)
                }
            }
            if seen.contains(routed_provider_id) {
                ids = vec![routed_provider_id]
            }
            for id in ids {
                if let Some(account) = providers.get_provider(id).filter(|a| {
                    a.enabled && a.descriptor.capabilities.usage_reporting && a.authenticated
                }) {
                    usage_provider = account;
                    usage_id = id.into();
                    break;
                }
            }
        }
    }
    if usage_provider.descriptor.capabilities.usage_reporting {
        if refresh_usage && usage_provider.can_refresh_authenticated_usage() {
            providers.schedule_usage_refresh(&usage_id, false)
        }
        let usage = providers.usage(&usage_id).values;
        let mut windows = vec![];
        for (field, reset, label_key) in [
            (
                "five_hour_remaining_percent",
                "five_hour_reset_after_seconds",
                "tgm.provider_quota_5h",
            ),
            (
                "remaining_percent",
                "reset_after_seconds",
                "tgm.provider_quota_week",
            ),
        ] {
            let Some(v) = usage.get(field).filter(|v| !v.is_null()) else {
                continue;
            };
            let remaining = general(v);
            if let Some(seconds) = usage
                .get(reset)
                .and_then(Value::as_f64)
                .filter(|_| show_reset_times)
            {
                windows.push(format!("{} - {remaining}%", _quota_countdown(seconds, l)))
            } else {
                windows.push(format!("{}: {remaining}%", label(label_key)))
            }
        }
        if windows.is_empty() {
            windows.push("—".into())
        }
        return Ok(if show_reset_times {
            format!(
                "📉 <b>{}:</b>\n{}",
                label("tgm.st_quota"),
                windows.join("\n")
            )
        } else {
            format!(
                "<b>{}:</b> {}",
                label("tgm.provider_quota"),
                windows.join(" · ")
            )
        });
    }
    let balance = if provider.descriptor.capabilities.composite {
        providers.execute(ProviderCommand {
            provider_id: model.model_id.clone(),
            action: "router_balance".into(),
            ..Default::default()
        })?
    } else {
        providers
            .usage(&model.provider_id)
            .values
            .remove("balance")
            .ok_or("balance")?
    };
    let prefix = if show_reset_times { "💰 " } else { "" };
    Ok(format!(
        "{prefix}<b>{}:</b> {:.2}$",
        label("tgm.provider_balance"),
        balance.as_f64().ok_or("Balance is not numeric")?
    ))
}
pub(super) fn token_counts(input: i64, cache: i64, output: i64, separator: &str) -> String {
    [("♻️", cache), ("⬆️", input - cache), ("⬇️", output)]
        .into_iter()
        .map(|(icon, count)| {
            let value = format_tokens(count);
            if let Some(number) = value.strip_suffix('M') {
                let number = number.trim_end_matches('0').trim_end_matches('.');
                format!("{icon}{number}M")
            } else {
                format!("{icon}{}", value.replace(".0K", "K"))
            }
        })
        .collect::<Vec<_>>()
        .join(separator)
}

#[allow(clippy::too_many_arguments)]
pub fn format_task_status(
    header: &str,
    requests: i64,
    tool_count: i64,
    input_tokens: i64,
    cache_tokens: i64,
    output_tokens: i64,
    history: &[String],
    l: &Localization<'_>,
    provider_status: &str,
    history_offset: usize,
    rich: bool,
    failed_tools: i64,
    agent_messages: Option<&IndexMap<usize, Vec<String>>>,
) -> String {
    let tokens = token_counts(input_tokens, cache_tokens, output_tokens, " · ");
    let label = |key: &str| tr(Some(l), key, json!({}));
    let title = if provider_status.is_empty() {
        header.into()
    } else {
        format!("{header}\n{provider_status}")
    };
    let mut tools = format!("<b>{}:</b> {tool_count}", label("tgm.st_calls"));
    if failed_tools != 0 {
        tools.push_str(&format!(
            " · {}",
            tr(Some(l), "tgm.sub_failed", json!({"count":failed_tools}))
        ))
    }
    let summary = format!(
        "{title}\n\n<b>{}:</b> {requests}\n{tools}\n<b>{}:</b> {tokens}",
        label("tgm.st_requests"),
        label("tgm.st_tokens")
    );
    if history.is_empty() && agent_messages.is_none_or(IndexMap::is_empty) {
        return summary;
    }
    let offset = history.len().saturating_sub(if rich { 100 } else { 20 });
    let items = &history[offset..];
    let mut start = history_offset + offset;
    let mut lines = vec![];
    for index in 0..=items.len() {
        let number = start + index;
        if let Some(messages) = agent_messages.and_then(|m| m.get(&number)) {
            for message in messages {
                let excerpt = if message.chars().count() > 400 {
                    format!("{}…", message.chars().take(399).collect::<String>())
                } else {
                    message.clone()
                };
                let escaped = splitlines(&excerpt)
                    .into_iter()
                    .map(|line| {
                        if line.is_empty() {
                            " ".into()
                        } else {
                            html_escape(line)
                        }
                    })
                    .collect::<Vec<_>>()
                    .join("\n");
                lines.push((number, format!("──────────\n<i>{escaped}</i>\n──────────")));
            }
        }
        let Some(entry) = items.get(index) else { break };
        let entry = if rich && entry.len() > 256 {
            format!(
                "{}…",
                &entry[..entry.floor_char_boundary(256 - '…'.len_utf8())]
            )
        } else {
            entry.clone()
        };
        lines.push((number, format!("{}. {}", number + 1, html_escape(&entry))));
    }
    let mut budget = if rich { 30000 } else { 3000 };
    let mut visible = vec![];
    for (number, line) in lines.into_iter().rev() {
        let size = line.len() + 4;
        if budget < size {
            break;
        }
        visible.push(line);
        start = number;
        budget -= size;
    }
    if start > 0 {
        visible.push(format!(
            "<i>{}</i>",
            tr(Some(l), "tgm.task_log_more", json!({"count":start}))
        ))
    }
    visible.reverse();
    format!("{summary}\n\n{}", visible.join("\n"))
}
pub fn format_tool_heading(
    call: &ToolCall,
    result: &ToolResult,
    token_counter: &dyn TokenCounter,
    l: &Localization<'_>,
) -> String {
    let mut heading = format!(
        "{} {}",
        tool_emoji(&result.name, Some(call)),
        call.tool_name
    );
    let target = _summarize_call_args(call, Some(l));
    if !target.is_empty() {
        heading.push(' ');
        heading.push_str(&target)
    }
    let output = result.model_output.as_deref().unwrap_or(&result.output);
    heading.push_str(&format!(
        " · ⬆️ {}",
        format_tokens(token_counter.count(output, ""))
    ));
    if result.status == "ok" {
        return format!("{heading}{}", line_stats(result, Some(l)));
    }
    format!(
        "{heading} · ✗ {}",
        tr(Some(l), "tgm.tool_exit", json!({"code":result.exit_code}))
    )
}
pub fn format_tool_parameters(call: &ToolCall) -> String {
    call.args
        .iter()
        .map(|(key, value)| {
            format!(
                "{key}={}",
                value
                    .as_str()
                    .map(str::to_string)
                    .unwrap_or_else(|| json_dumps(value, false))
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}
pub fn format_invocation(call: &ToolCall) -> String {
    if call.is_shell() {
        let command = call
            .args
            .get("command")
            .filter(|v| truthy(v))
            .map(value_text)
            .unwrap_or_default();
        return if command.trim().is_empty() {
            String::new()
        } else {
            format!("<pre>{}</pre>", html_escape(command.trim()))
        };
    }
    call.args
        .iter()
        .map(|(k, v)| {
            let text = if let Some(values) = v.as_array() {
                values.iter().map(value_text).collect::<Vec<_>>().join(", ")
            } else {
                value_text(v)
            };
            let value = trunc(splitlines(&text).join(" ").trim(), 200, None);
            format!(
                "<blockquote>{}={}</blockquote>",
                html_escape(k),
                html_escape(&value)
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}
pub fn format_tool_result(
    call: Option<&ToolCall>,
    result: &ToolResult,
    settings: &dyn SettingsPort,
    l: &Localization<'_>,
) -> String {
    let icon = tool_emoji(&result.name, call);
    let elapsed = if result.elapsed != 0. {
        format!(" · {}", l.format_duration(result.elapsed, true, false))
    } else {
        String::new()
    };
    let mut message = if result.status == "ok" {
        format!("{icon}{elapsed}{}", line_stats(result, Some(l)))
    } else {
        format!(
            "✗ {icon}{elapsed} · {}",
            tr(Some(l), "tgm.tool_exit", json!({"code":result.exit_code}))
        )
    };
    let output = result.output.trim();
    if !truthy(&settings.get("telegram_tool_io", true.into())) {
        if result.status != "ok" && !output.is_empty() {
            message.push_str(&format!(
                "\n<i>{}</i>",
                html_escape(&trunc(first(output).trim(), 200, Some(l)))
            ))
        }
        return message;
    }
    if let Some(invocation) = call.map(format_invocation).filter(|s| !s.is_empty()) {
        message.push('\n');
        message.push_str(&invocation)
    }
    if !output.is_empty() {
        message.push_str(&format!(
            "\n<pre>{}</pre>",
            html_escape(&trunc(output, 1200, Some(l)))
        ))
    }
    message
}
pub fn format_plan(plan: &Plan, l: &Localization<'_>) -> String {
    let mut lines = vec![format!(
        "📋 <b>{}</b> [{}]",
        tr(Some(l), "tgm.task_plan", json!({})),
        plan.progress_str()
    )];
    if !plan.goal.is_empty() {
        lines.push(format!(
            "<i>{}</i>",
            html_escape(&trunc(&plan.goal, 200, Some(l)))
        ))
    }
    for (index, step) in plan.steps.iter().enumerate() {
        let icon = match step.status {
            StepStatus::Pending => "⏳",
            StepStatus::InProgress => "▶️",
            StepStatus::Done => "✅",
            StepStatus::Skipped => "⏭",
        };
        let title = step
            .title
            .strip_prefix(icon)
            .map(str::trim_start)
            .unwrap_or(&step.title);
        lines.push(format!(
            "{icon} <b>{}.</b> {}",
            index + 1,
            html_escape(&trunc(title, 200, Some(l)))
        ));
    }
    lines.join("\n")
}
pub fn format_status(message: &str, level: &str, l: Option<&Localization<'_>>) -> String {
    let emoji = match level {
        "info" => "ℹ️",
        "warning" => "⚠️",
        "error" => "❌",
        "success" => "✅",
        _ => "•",
    };
    format!("{emoji} {}", html_escape(&trunc(message, 500, l)))
}
pub fn format_assistant(
    text: &str,
    cancelled: bool,
    settings: &dyn SettingsPort,
) -> Option<String> {
    let answer = super::rich_format::Answer::from_model(text, cancelled)?;
    // Match the source's native fallback when chatgpt_md_converter isn't installed.
    let mut rendered = html_escape(&answer.text);
    let localization = Localization::new(settings);
    if cancelled {
        let label = tr(Some(&localization), "tgm.assistant_interrupted", json!({}));
        rendered = format!("⏹ <i>{label}</i>\n{rendered}").trim_end().into()
    }
    if truthy(&settings.get("telegram_assistant_header", false.into())) {
        let label = tr(Some(&localization), "tgm.assistant", json!({}));
        rendered = format!("🤖 <b>{label}</b>\n{rendered}")
    }
    Some(rendered)
}
pub fn format_reasoning(text: &str, l: &Localization<'_>) -> Option<String> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    let label = tr(Some(l), "tgm.thinking", json!({}));
    let render = |limit| {
        format!(
            "💭 <i>{label}</i>\n<blockquote>{}</blockquote>",
            html_escape(&trunc(text, limit, Some(l)))
        )
    };
    let mut rendered = render(_MAX_OUTPUT);
    if rendered.chars().count() > 4096 {
        rendered = render(800)
    }
    Some(rendered)
}
