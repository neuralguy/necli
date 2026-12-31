use super::{
    formatting::{format_cost, format_tokens},
    localization::{format_duration, format_duration_value, t},
    time::format_local,
};
use crate::{
    application::sessions::{
        session::Session,
        transcript::{
            deserialize_tool_result, message_tool_calls, pair_tool_results, parse_tool_results,
        },
    },
    core::{
        model_mapper::{json_dumps, truthy, value_text},
        models::{
            primitives::JsonMap,
            session::Message,
            tools::{ToolCall, ToolResult},
        },
        ports::tokens::TokenCounter,
    },
};
use serde_json::{json, Value};

fn fence(text: &str, lang: &str) -> String {
    let mut marker = "\x60\x60\x60".to_owned();
    while text.contains(&marker) {
        marker.push('\x60');
    }
    format!("{marker}{lang}\n{text}\n{marker}")
}

fn number(v: Option<&Value>) -> i64 {
    v.and_then(crate::core::models::usage::int_value)
        .unwrap_or_default()
}
fn number_key(m: &JsonMap, k: &str) -> i64 {
    number(m.get(k))
}

fn assistant_meta(message: &Message, language: &str) -> String {
    let mut parts = Vec::new();
    if !message.model.is_empty() {
        parts.push(message.model.clone());
    }
    if let Some(duration) = message.duration.filter(|&d| d != 0.0) {
        parts.push(format_duration(duration, language, false, false));
    }
    let usage = |key| message.usage.as_ref().and_then(|u| u.get(key));
    let input = number(usage("input"));
    let output = match number(usage("output")) {
        0 => message.tokens,
        n => n,
    };
    let cache = number(usage("cache_read"));
    let mut tokens = Vec::new();
    if cache != 0 {
        tokens.push(format!("♻{}", format_tokens(cache)));
    }
    if input != 0 {
        tokens.push(format!("↑{}", format_tokens(input - cache)));
    }
    if output != 0 {
        tokens.push(format!("↓{}", format_tokens(output)));
    }
    if !tokens.is_empty() {
        parts.push(tokens.join(" "));
    }
    if parts.is_empty() {
        String::new()
    } else {
        format!(" ({})", parts.join(" · "))
    }
}

/// Session Markdown uses json.dumps(..., ensure_ascii=False, indent=2).
/// Pretty-print the nested structure while retaining scalar spelling;
/// serializing a raw serde_json number can change both text and token counts.
fn input_json(args: &JsonMap) -> String {
    fn value(out: &mut String, v: &Value, depth: usize) {
        match v {
            Value::Object(map) => object(out, map, depth),
            Value::Array(values) if !values.is_empty() => {
                out.push('[');
                for (i, item) in values.iter().enumerate() {
                    if i != 0 {
                        out.push(',');
                    }
                    indent(out, depth + 1);
                    value(out, item, depth + 1);
                }
                indent(out, depth);
                out.push(']');
            }
            _ => out.push_str(&json_dumps(v, false)),
        }
    }
    fn indent(out: &mut String, depth: usize) {
        out.push('\n');
        for _ in 0..depth {
            out.push_str("  ");
        }
    }
    fn object(out: &mut String, map: &JsonMap, depth: usize) {
        out.push('{');
        for (i, (k, v)) in map.iter().enumerate() {
            if i != 0 {
                out.push(',');
            }
            indent(out, depth + 1);
            out.push_str(&serde_json::to_string(k).expect("JSON string key"));
            out.push_str(": ");
            value(out, v, depth + 1);
        }
        if !map.is_empty() {
            indent(out, depth);
        }
        out.push('}');
    }
    let mut out = String::new();
    object(&mut out, args, 0);
    out
}

fn tool_block(
    call: &ToolCall,
    result: &ToolResult,
    token_counter: &dyn TokenCounter,
    model: &str,
) -> Result<String, String> {
    let input = input_json(&call.args);
    let input_tokens = format_tokens(token_counter.count(&input, model));
    let output_tokens = format_tokens(token_counter.count(&result.output, model));
    let name = if call.tool_name.is_empty() {
        &result.name
    } else {
        &call.tool_name
    };
    let output = if result.output.is_empty() {
        "(no output)"
    } else {
        &result.output
    };
    Ok(format!("**Tool: {name} · ↑{input_tokens} ↓{output_tokens}**\n\n**Input:**\n\n{}\n\n**Output:**\n\n{}",
        fence(&input,"json"),fence(output,"")))
}

fn worked_block(content: &str, language: &str) -> Result<String, String> {
    let summary: JsonMap = serde_json::from_str(content).map_err(|e| e.to_string())?;
    let outcome = summary
        .get("outcome")
        .map(value_text)
        .unwrap_or_else(|| "worked".into());
    let label = t(&format!("status.{outcome}"), language, &JsonMap::new())?;
    let model = summary
        .get("model")
        .filter(|v| truthy(v))
        .map(|v| format!(" ({})", value_text(v)))
        .unwrap_or_default();
    let elapsed = format_duration_value(
        summary.get("elapsed").unwrap_or(&Value::Null),
        language,
        false,
        false,
    );
    let mut lines = vec![format!("**{label}{model} {elapsed}**")];
    for (prefix, title) in [("", "Main"), ("subagent_", "Subagents")] {
        let n = |key| number(summary.get(&format!("{prefix}{key}")));
        let (requests, calls, cache, input, output) = (
            n("ai_requests"),
            n("calls"),
            n("cache_read_tokens"),
            n("input_tokens"),
            n("output_tokens"),
        );
        if !prefix.is_empty()
            && [requests, calls, cache, input, output]
                .iter()
                .all(|n| *n == 0)
        {
            continue;
        }
        let estimated = if prefix.is_empty() && summary.get("output_estimated").is_some_and(truthy)
        {
            "~"
        } else {
            ""
        };
        lines.push(format!(
            "{title}: {requests} requests · {calls} calls · ♻{} ↑{} ↓{estimated}{}",
            format_tokens(cache),
            format_tokens(input - cache),
            format_tokens(output)
        ));
    }
    Ok(lines.join("  \n"))
}

fn field<'a>(map: &'a JsonMap, key: &str) -> Result<&'a Value, String> {
    map.get(key).ok_or_else(|| format!("Missing field: {key}"))
}

/// Build the complete Markdown transcript of one session.
pub fn build_export_markdown(session: &Session, language: &str) -> Result<String, String> {
    let (sub_input, sub_output, sub_cache) = (
        session.subagent_input_tokens,
        session.subagent_output_tokens,
        session.subagent_cache_read_tokens,
    );
    let tokens_line = format!(
        "↑{} in · ↓{} out · ♻{} cache · {} total",
        format_tokens(
            session.input_tokens()? + sub_input - session.cache_read_tokens() - sub_cache
        ),
        format_tokens(session.output_tokens() + sub_output),
        format_tokens(session.cache_read_tokens() + sub_cache),
        format_tokens(session.total_tokens()? + sub_input + sub_output)
    );
    let title = if session.title.is_empty() {
        &session.id
    } else {
        &session.title
    };
    let estimated = if session.agent_cost_estimate()?.is_some() {
        format!("≈{}", format_cost(session.total_cost()?))
    } else {
        "—".into()
    };
    let header=format!("# {title}\n\n**Session ID:** {}\n**Created:** {}\n**Updated:** {}\n\n**Tokens:** {tokens_line}  \n**Total cost:** {estimated}",
        session.id,format_local(session.created_at,false)?,format_local(session.updated_at,false)?);
    let mut blocks = Vec::new();
    let mut pending_calls = Vec::new();
    for (i, message) in session.messages.iter().enumerate() {
        let ts = message.timestamp;
        let i = i as i64;
        match message.role.as_str() {
            "user" if !message.synthetic => {
                let content = message.content()?;
                if !content.starts_with("[BACKGROUND WORK FINISHED]") {
                    blocks.push((ts, i, format!("## User\n\n{content}")));
                }
            }
            "assistant" => blocks.push((
                ts,
                i,
                format!(
                    "## Assistant{}\n\n{}",
                    assistant_meta(message, language),
                    message.content()?
                ),
            )),
            "worked" => blocks.push((ts, i, worked_block(&message.content()?, language)?)),
            "tool_call" => pending_calls.extend(message_tool_calls(message)?),
            "tool_result" | "background_result" => {
                let records = message.tool_results()?;
                let results = if records.is_empty() {
                    parse_tool_results(&message.content()?)
                } else {
                    records
                        .iter()
                        .map(deserialize_tool_result)
                        .collect::<Result<Vec<_>, _>>()?
                };
                let mut background_calls = Vec::new();
                let calls = if message.role == "background_result" {
                    background_calls.extend(message_tool_calls(message)?);
                    &mut background_calls
                } else {
                    &mut pending_calls
                };
                for (call, result) in pair_tool_results(calls, results) {
                    if call.tool_name == "compress_history" && result.status == "ok" {
                        if let Some(text) = call.args.get("text").and_then(Value::as_str) {
                            if session.compressions.iter().any(|record| {
                                record.summary.strip_prefix(text).is_some_and(|suffix| {
                                    suffix.is_empty() || suffix.starts_with("\n\n[Active plan]\n")
                                })
                            }) {
                                continue;
                            }
                        }
                    }
                    blocks.push((
                        ts,
                        i,
                        tool_block(
                            &call,
                            &result,
                            session.token_counter.as_ref(),
                            session.last_model(),
                        )?,
                    ));
                }
            }
            _ => {}
        }
    }
    let compression_block = |summary: &str, model: &str| {
        let tokens = format_tokens(session.token_counter.count(summary, model));
        format!(
            "**Tool: compress_history · ↓{tokens}**\n\n**Output:**\n\n{}",
            fence(summary, "")
        )
    };
    for record in &session.compressions {
        blocks.push((
            record.timestamp,
            session.messages.len() as i64,
            compression_block(&record.summary, &record.model),
        ));
    }
    let legacy = session.legacy_compression_summary()?;
    if !legacy.is_empty() {
        blocks.push((
            session.messages[1].timestamp,
            1,
            compression_block(&legacy, session.last_model()),
        ));
    }
    let mut running = Vec::new();
    for item in &session.subagent_activity {
        let worker = item.materialize()?;
        let model = field(&worker, "model")?
            .as_str()
            .ok_or("Worker model is not a string")?;
        let worker_index = number(Some(field(&worker, "index")?));
        let meta=assistant_meta(&Message {
            model:model.into(),
            usage:json!({"input":field(&worker,"input_tokens")?,"output":field(&worker,"output_tokens")?,"cache_read":number_key(&worker,"cache_read_tokens")}).as_object().cloned(),
            ..Message::new("assistant","")
        },language);
        for activity in field(&worker, "calls")?
            .as_array()
            .ok_or("Expected worker calls")?
        {
            let activity = activity.as_object().ok_or("Expected worker call record")?;
            let call = ToolCall {
                tool_name: value_text(field(activity, "name")?),
                args: field(activity, "args")?
                    .as_object()
                    .ok_or("Expected call args")?
                    .clone(),
                id: value_text(field(activity, "id")?),
                ..Default::default()
            };
            let started = field(activity, "started_at")?
                .as_f64()
                .ok_or("Expected start timestamp")?;
            let heading = format!(
                "## Subagent {}{meta}\n\n---\n\n**Started:** {}",
                worker_index + 1,
                format_local(started, false)?
            );
            let ended = field(activity, "finished_at")?;
            if ended.is_null() {
                let input = input_json(&call.args);
                let count = format_tokens(session.token_counter.count(&input, model));
                let block = format!(
                    "{heading}\n\n**Tool: {} · ↑{count} · running**\n\n**Input:**\n\n{}",
                    call.tool_name,
                    fence(&input, "json")
                );
                running.push((started, running.len() as i64, block));
            } else {
                let end = ended.as_f64().ok_or("Expected finish timestamp")?;
                let result = deserialize_tool_result(
                    field(activity, "result")?
                        .as_object()
                        .ok_or("Expected tool result")?,
                )?;
                let tool = tool_block(&call, &result, session.token_counter.as_ref(), model)?;
                let order = number(Some(field(activity, "completion_order")?));
                blocks.push((
                    end,
                    order,
                    format!(
                        "{heading}\n\n**Finished:** {}\n\n{tool}",
                        format_local(end, false)?
                    ),
                ));
            }
        }
    }
    blocks.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    running.sort_by(|a, b| a.0.total_cmp(&b.0));
    let text = std::iter::once(header)
        .chain(blocks.into_iter().chain(running).map(|(_, _, text)| text))
        .collect::<Vec<_>>()
        .join("\n\n---\n\n");
    Ok(text + "\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exported_input_uses_padded_exponents_and_nested_indentation() {
        let args: JsonMap = serde_json::from_str(
            r#"{"ключ": [1.50e-05, {"field": true}, [], {}], "escaped\nkey": "text"}"#,
        )
        .unwrap();
        assert_eq!(
            input_json(&args),
            r#"{
  "ключ": [
    1.5e-05,
    {
      "field": true
    },
    [],
    {}
  ],
  "escaped\nkey": "text"
}"#
        );
        assert_eq!(input_json(&JsonMap::new()), "{}");
    }
}
