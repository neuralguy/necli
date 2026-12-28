use super::{
    event_mirror::{format_task_status, task_status_header, task_tool_entry, tr},
    rich_format::{without_infographics, Answer},
};
use crate::{
    application::{
        sessions::{
            session::{Message, Session},
            transcript::{
                deserialize_tool_result, message_tool_calls, pair_tool_results, parse_tool_results,
            },
        },
        splitlines,
    },
    core::models::{
        tools::{ToolCall, ToolExecutionRecord, ToolResult},
        usage::{cache_read_part, usage_parts},
    },
    interfaces::shared::{localization::Localization, session_history::completed_tasks},
};
use indexmap::IndexMap;
use serde_json::json;
use std::{
    fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

#[derive(Clone, Debug, Default, PartialEq)]
pub struct ArchivedTask {
    pub standard_summary: String,
    pub rich_summary: String,
    pub tools: Vec<(ToolCall, ToolResult)>,
    pub answer: Answer,
    pub session_id: String,
    pub has_log: bool,
}
pub fn _archived_task(
    prompt: &Message,
    messages: &[Message],
    answer: &str,
    directory: &Path,
    l: &Localization<'_>,
    session_id: &str,
) -> Result<ArchivedTask, String> {
    let (mut requests, mut input_tokens, mut cache_tokens, mut output_tokens) = (0, 0, 0, 0);
    let mut tools = vec![];
    let mut pending_calls = vec![];
    let mut completion_saved = false;
    let mut agent_messages = IndexMap::<usize, Vec<String>>::new();
    let mut intermediate_text = String::new();
    for message in messages {
        match message.role.as_str() {
            "assistant" => {
                requests += 1;
                intermediate_text = without_infographics(&message.content()?).trim().into();
                if message.intermediate && !intermediate_text.is_empty() {
                    agent_messages
                        .entry(tools.len())
                        .or_default()
                        .push(std::mem::take(&mut intermediate_text))
                }
                if completion_saved {
                    completion_saved = false;
                    continue;
                }
                let (incoming, outgoing) = usage_parts(message.usage.as_ref());
                input_tokens += incoming;
                output_tokens += outgoing;
                cache_tokens += cache_read_part(message.usage.as_ref());
            }
            "tool_call" => {
                let calls = message_tool_calls(message)?;
                if !intermediate_text.is_empty()
                    && calls.iter().any(|call| call.tool_name != "finish")
                {
                    agent_messages
                        .entry(tools.len())
                        .or_default()
                        .push(std::mem::take(&mut intermediate_text));
                }
                pending_calls.extend(calls);
            }
            "tool_result" => {
                let results = message.tool_results()?;
                let mut pairs = vec![];
                if results.is_empty() {
                    pairs = pair_tool_results(
                        &mut pending_calls,
                        parse_tool_results(&message.content()?),
                    );
                } else {
                    for stored in results {
                        if let Some(value) = stored.get("execution_record") {
                            let record = ToolExecutionRecord::from_dict(
                                value.as_object().ok_or("invalid execution record")?,
                            )?;
                            pending_calls.retain(|p| p.id != record.call.id);
                            pairs.push((record.call, record.result));
                        } else {
                            pairs.extend(pair_tool_results(
                                &mut pending_calls,
                                vec![deserialize_tool_result(&stored)?],
                            ))
                        }
                    }
                }
                for (call, result) in pairs {
                    if result.name == "finish" && result.status == "ok" && !result.output.is_empty()
                    {
                        completion_saved = true
                    }
                    if result.name != "finish" {
                        tools.push((call, result))
                    }
                }
            }
            _ => {}
        }
    }
    let history = tools
        .iter()
        .map(|(call, result)| task_tool_entry(Some(call), result, Some(l)))
        .collect::<Vec<_>>();
    let mut summaries = vec![];
    let mut saved_standard: Option<String> = None;
    for rich in [false, true] {
        let path = task_preview_path(directory, &prompt.id, rich);
        let mut summary = match fs::read_to_string(path) {
            Ok(saved) => saved.replace("\r\n", "\n").replace('\r', "\n").replacen(
                "📨 <i>task — ",
                "📨 <i>",
                1,
            ),
            Err(error) if error.kind() == ErrorKind::NotFound => {
                let mut summary = format_task_status(
                    &task_status_header(&prompt.content()?),
                    requests,
                    history.len() as i64,
                    input_tokens,
                    cache_tokens,
                    output_tokens,
                    &history,
                    l,
                    "",
                    0,
                    rich,
                    0,
                    Some(&agent_messages),
                );
                if let Some(saved) = saved_standard.as_ref().filter(|_| rich) {
                    if history.len() > 20 {
                        let sections = saved.splitn(4, "\n\n").collect::<Vec<_>>();
                        summary = sections
                            .iter()
                            .take(2)
                            .copied()
                            .chain(summary.splitn(3, "\n\n").skip(2))
                            .chain(sections.iter().skip(3).copied())
                            .collect::<Vec<_>>()
                            .join("\n\n");
                    } else {
                        summary = saved.clone()
                    }
                }
                summaries.push(summary);
                continue;
            }
            Err(error) => return Err(error.to_string()),
        };
        let (header, body) = summary.split_once("\n\n").unwrap_or((&summary, ""));
        let (counters, tail) = body
            .split_once("\n\n")
            .map_or((body, String::new()), |(c, tail)| {
                (c, format!("\n\n{tail}"))
            });
        let lines = splitlines(counters);
        if matches!(lines.len(), 2 | 3) {
            let value = |line: &str| {
                line.split_once(":</b> ")
                    .map(|(_, tail)| tail.to_string())
                    .unwrap_or_default()
            };
            let requests_value = value(lines[0]);
            let tokens_value = value(lines.last().unwrap());
            if !requests_value.is_empty()
                && requests_value.chars().all(|c| c.is_ascii_digit())
                && !tokens_value.is_empty()
            {
                let label = |key: &str| tr(Some(l), key, json!({}));
                summary=format!("{header}\n\n<b>{}:</b> {requests_value}\n<b>{}:</b> {}\n<b>{}:</b> {tokens_value}{tail}",label("tgm.st_requests"),label("tgm.st_calls"),history.len(),label("tgm.st_tokens"));
            }
        }
        if !rich {
            saved_standard = Some(summary.clone())
        }
        summaries.push(summary);
    }
    Ok(ArchivedTask {
        standard_summary: summaries.remove(0),
        rich_summary: summaries.remove(0),
        has_log: !tools.is_empty() || !agent_messages.is_empty(),
        tools,
        answer: Answer {
            text: without_infographics(answer).trim().into(),
            cancelled: false,
        },
        session_id: session_id.into(),
    })
}
pub fn task_preview_path(directory: &Path, message_id: &str, rich: bool) -> PathBuf {
    let extension = if rich { "rich.html" } else { "html" };
    let name = message_id
        .as_bytes()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    directory
        .join("telegram_task_previews")
        .join(format!("{name}.{extension}"))
}
pub fn session_history(
    session: &Session,
    directory: &Path,
    l: &Localization<'_>,
) -> Result<Vec<ArchivedTask>, String> {
    completed_tasks(session, 5)?
        .into_iter()
        .map(|(prompt, messages, answer)| {
            _archived_task(&prompt, &messages, &answer, directory, l, &session.id)
        })
        .collect()
}
