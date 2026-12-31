use super::{
    attachment_context::append_attachment_context,
    conversation::{ApiSession, ImageReader},
    model_images::{retain_available_images, IMAGE_DELETED},
    prompts::runtime_events::{event_user_message, is_runtime_event, runtime_user_message},
    sessions::session::Session,
};
use crate::core::{
    model_mapper::{truthy, value_text},
    models::{
        primitives::JsonMap,
        provider_messages::{AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage},
        session::Message,
    },
};
use indexmap::{IndexMap, IndexSet};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    borrow::Cow,
    collections::{HashMap, VecDeque},
    path::PathBuf,
};
use uuid::Uuid;

fn id(call: &JsonMap) -> &str {
    call.get("id").and_then(Value::as_str).unwrap_or("")
}
fn name(call: &JsonMap) -> &str {
    call.get("name")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or("tool")
}

fn ensure_call_id(mut call: JsonMap) -> JsonMap {
    if !call.get("id").is_some_and(truthy) {
        call.insert(
            "id".into(),
            format!("call_{}", &Uuid::new_v4().simple().to_string()[..16]).into(),
        );
    }
    call
}
pub fn _ensure_tool_call_ids(tool_calls: &[JsonMap]) -> Vec<JsonMap> {
    tool_calls.iter().cloned().map(ensure_call_id).collect()
}
pub fn _pending_native_tool_calls(messages: &[BaseMessage]) -> Vec<JsonMap> {
    let Some(index) = messages.iter().rposition(|m| m.role == AIMessage::ROLE) else {
        return vec![];
    };
    let calls = &messages[index].tool_calls;
    if calls.is_empty() {
        return vec![];
    }
    // Older histories can contain missing or repeated IDs. Each reply
    // discharges one call, not every call that shares an ID.
    let mut used = HashMap::<_, usize>::new();
    for message in &messages[index + 1..] {
        if message.role == ToolMessage::ROLE {
            *used.entry(message.tool_call_id.as_str()).or_default() += 1;
        }
    }
    calls
        .iter()
        .filter(|call| match used.get_mut(id(call)) {
            Some(count) if *count > 0 => {
                *count -= 1;
                false
            }
            _ => true,
        })
        .cloned()
        .collect()
}
pub fn close_pending_native_tool_calls(api_session: &mut ApiSession, reason: &str) -> i64 {
    let pending = _pending_native_tool_calls(&api_session.messages);
    for call in &pending {
        api_session.messages.push(
            ToolMessage::with_call(format!("(skipped: {reason})"), id(call), name(call)).into(),
        );
    }
    pending.len() as i64
}
pub fn _structured_result_content(result: &JsonMap) -> String {
    let mut content = result
        .get("output")
        .filter(|v| truthy(v))
        .map(value_text)
        .unwrap_or_default()
        .trim_end()
        .to_owned();
    if let Some(code) = result.get("exit_code").filter(|v| truthy(v)) {
        if !content.is_empty() {
            content.push('\n');
        }
        content.push_str(&format!("[exit {}]", value_text(code)));
    }
    if content.is_empty() {
        "(no output)".into()
    } else {
        content
    }
}

/// Pair canonical results by identity, then older results by name and call order.
pub fn build_native_tool_messages(
    pending_calls: &[JsonMap],
    tool_results: &[JsonMap],
) -> Result<Vec<ToolMessage>, String> {
    let mut by_id: IndexMap<&str, VecDeque<&JsonMap>> = IndexMap::new();
    let mut by_name: IndexMap<&str, VecDeque<&JsonMap>> = IndexMap::new();
    for result in tool_results {
        let record_id = result
            .get("execution_record")
            .filter(|r| !r.is_null())
            .map(|record| {
                record["call"]["id"]
                    .as_str()
                    .ok_or("missing execution record call id")
            })
            .transpose()?;
        let identity = record_id.filter(|s| !s.is_empty()).or_else(|| {
            result
                .get("source_call_id")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
        });
        if let Some(identity) = identity {
            by_id.entry(identity).or_default().push_back(result);
        } else {
            by_name.entry(name(result)).or_default().push_back(result);
        }
    }
    let mut output = Vec::with_capacity(pending_calls.len());
    for call in pending_calls {
        let result = by_id
            .get_mut(id(call))
            .and_then(VecDeque::pop_front)
            .or_else(|| by_name.get_mut(name(call))?.pop_front());
        let content = result
            .map(_structured_result_content)
            .unwrap_or_else(|| "(no output)".into());
        let mut message = ToolMessage::with_call(content, id(call), name(call));
        if let Some(record) = result
            .and_then(|r| r.get("execution_record"))
            .filter(|v| !v.is_null())
        {
            message
                .additional_kwargs
                .insert("execution_record".into(), record.clone());
        }
        output.push(message);
    }
    if let Some(last) = output.last_mut() {
        let extras = by_id
            .into_values()
            .chain(by_name.into_values())
            .flatten()
            .map(_structured_result_content)
            .collect::<Vec<_>>();
        if !extras.is_empty() {
            last.content = format!(
                "{}\n\n{}",
                last.content.as_str().unwrap_or(""),
                extras.join("\n\n")
            )
            .trim()
            .into();
        }
    }
    Ok(output)
}
pub fn _split_tool_result_segments(content: &str, count: usize) -> Vec<String> {
    if count == 0 {
        return vec![];
    }
    let mut segments = vec![];
    let mut current = vec![];
    for line in content.split('\n') {
        if line.starts_with("$ ") && !current.is_empty() {
            segments.push(current.join("\n"));
            current.clear();
        }
        current.push(line);
    }
    if !current.is_empty() {
        segments.push(current.join("\n"));
    }
    if segments.len() > count {
        let tail = segments.split_off(count - 1).join("\n");
        segments.push(tail);
    }
    while segments.len() < count {
        segments.push("(no output)".into());
    }
    segments
        .into_iter()
        .map(|s| {
            if s.trim().is_empty() {
                "(no output)".into()
            } else {
                s.trim().into()
            }
        })
        .collect()
}

fn flush_head(messages: &mut Vec<BaseMessage>, head: &mut Vec<String>) {
    if head.is_empty() {
        return;
    }
    let mut message = SystemMessage::new(head.join("\n\n"));
    if head
        .iter()
        .any(|s| s.trim_start().starts_with("[compressed"))
    {
        message
            .additional_kwargs
            .insert("compressed".into(), true.into());
    }
    messages.push(message.into());
    head.clear();
}
fn flush_pending_calls(messages: &mut Vec<BaseMessage>, pending: &mut Vec<JsonMap>) {
    for call in pending.drain(..) {
        messages.push(
            ToolMessage::with_call("(skipped: cancelled by runtime)", id(&call), name(&call))
                .into(),
        );
    }
}
fn attach_inline_system(messages: &mut Vec<BaseMessage>, inline: &mut Vec<String>) {
    if inline.is_empty() {
        return;
    }
    let prefix = inline.join("\n\n");
    inline.clear();
    if let Some(previous) = messages
        .iter_mut()
        .rev()
        .find(|m| m.role == HumanMessage::ROLE && m.content.is_string())
    {
        previous.content = format!("{}\n\n{prefix}", previous.content.as_str().unwrap()).into();
    } else {
        messages.push(HumanMessage::new(prefix).into());
    }
}

pub fn restore_api_session_history(
    session: &Session,
    api_session: &mut ApiSession,
) -> Result<i64, String> {
    let (messages, loaded) = build_api_session_history(session, api_session.read_images.as_ref())?;
    api_session.messages = messages;
    Ok(loaded)
}

/// Borrow resident fields or consume a single archive snapshot. A second
/// read for attachments or calls could otherwise mix two archive revisions.
#[derive(Default, Deserialize)]
#[serde(default)]
struct HistoryPayload<'a> {
    content: Cow<'a, str>,
    attachments: Cow<'a, [Value]>,
    tool_calls: Cow<'a, [JsonMap]>,
    tool_results: Cow<'a, [JsonMap]>,
}

impl<'a> HistoryPayload<'a> {
    fn read(message: &'a Message) -> Result<Self, String> {
        if let Some(reference) = &message.archive_reference {
            return serde_json::from_value(Value::Object(reference.load()?))
                .map_err(|error| error.to_string());
        }
        Ok(Self {
            content: Cow::Borrowed(&message.content),
            attachments: Cow::Borrowed(&message.attachments),
            tool_calls: Cow::Borrowed(&message.tool_calls),
            tool_results: Cow::Borrowed(&message.tool_results),
        })
    }
}

fn normalized_call(item: &JsonMap) -> JsonMap {
    let field = |key| item.get(key).filter(|v| truthy(v)).cloned();
    ensure_call_id(JsonMap::from_iter([
        (
            "name".into(),
            field("name").unwrap_or_else(|| "shell".into()),
        ),
        ("args".into(), field("args").unwrap_or_else(|| json!({}))),
        ("id".into(), id(item).into()),
    ]))
}

/// Read a candidate history in isolation. Lazy payloads can fail partway
/// through, so callers should not mutate the active conversation until done.
pub(crate) fn build_api_session_history(
    session: &Session,
    read_images: Option<&ImageReader>,
) -> Result<(Vec<BaseMessage>, i64), String> {
    let mut pending = Vec::new();
    let source_messages = session.active_messages()?;
    let mut messages = Vec::with_capacity(source_messages.len());
    let mut loaded = 0;
    if let Some(compression) = session.latest_compression() {
        messages.push(runtime_user_message("compressed_context", &compression.summary)?.into());
        loaded += 1;
    }
    let mut head = vec![];
    let mut inline = vec![];
    let mut seen_user = false;
    for message in source_messages {
        let role = message.role.as_str();
        let HistoryPayload {
            content,
            attachments,
            tool_calls,
            tool_results,
        } = HistoryPayload::read(message)?;
        if matches!(role, "worked" | "background_result") {
            continue;
        }
        if content.is_empty()
            && (role != "user" || attachments.is_empty())
            && !matches!(role, "tool_result" | "tool_call")
        {
            continue;
        }
        loaded += 1;
        if role == "system" {
            if seen_user {
                inline.push(content.into_owned())
            } else {
                head.push(content.into_owned())
            }
            continue;
        }
        if !seen_user {
            flush_head(&mut messages, &mut head);
        }
        if !pending.is_empty() && !matches!(role, "tool_result" | "tool_call") {
            flush_pending_calls(&mut messages, &mut pending);
        }
        if matches!(role, "assistant" | "tool_result" | "tool_call") {
            attach_inline_system(&mut messages, &mut inline);
        }
        match role {
            "assistant" => {
                messages.push(AIMessage::new(content.into_owned()).into());
                pending.clear();
            }
            "user" => {
                seen_user = true;
                let mut full = append_attachment_context(&content, &attachments)?;
                if !inline.is_empty() {
                    full = format!("{}\n\n{full}", inline.join("\n\n"));
                    inline.clear();
                }
                let images = attachments
                    .iter()
                    .filter(|item| item.is_object() && item.get("is_image").is_some_and(truthy));
                let mut descriptions = IndexSet::new();
                for item in images.clone() {
                    let Some(value) = item.get("description").filter(|s| truthy(s)) else {
                        continue;
                    };
                    let description = value_text(value).trim().to_owned();
                    if description == IMAGE_DELETED {
                        full.push_str("\n\n");
                        full.push_str(IMAGE_DELETED);
                    } else if !description.is_empty() {
                        descriptions.insert(description);
                    }
                }
                if !descriptions.is_empty() {
                    full.push_str(&format!(
                        "\n\n<image_descriptions>\n{}\n</image_descriptions>",
                        descriptions.into_iter().collect::<Vec<_>>().join("\n\n")
                    ));
                }
                let mut paths = images
                    .filter(|item| !item.get("description").is_some_and(truthy))
                    .filter_map(|item| {
                        item.get("path")
                            .filter(|p| truthy(p))
                            .map(|p| PathBuf::from(value_text(p)))
                    })
                    .collect::<Vec<_>>();
                let human = if !paths.is_empty() {
                    if let Some(mut parts) = read_images.and_then(|read| read(&paths).ok()) {
                        retain_available_images(&mut paths, &parts);
                        if !full.is_empty() {
                            parts.insert(0, json!({"type":"text","text":full}));
                        }
                        let mut human = HumanMessage::new(parts);
                        if !paths.is_empty() {
                            human
                                .additional_kwargs
                                .insert("image_paths".into(), json!(paths));
                        }
                        human
                    } else {
                        let notices = paths
                            .iter()
                            .map(|p| {
                                format!("[Previous image attachment unavailable: {}]", p.display())
                            })
                            .collect::<Vec<_>>()
                            .join("\n");
                        HumanMessage::new(format!("{full}\n\n{notices}").trim())
                    }
                } else if message.synthetic && is_runtime_event(&full) {
                    event_user_message(&full)?
                } else {
                    HumanMessage::new(full)
                };
                messages.push(human.into());
            }
            "tool_result" => {
                seen_user = true;
                if !pending.is_empty() {
                    if !tool_results.is_empty() {
                        messages.extend(
                            build_native_tool_messages(&pending, &tool_results)?
                                .into_iter()
                                .map(BaseMessage::from),
                        );
                    } else {
                        let segments = _split_tool_result_segments(&content, pending.len());
                        for (call, segment) in pending.iter().zip(segments) {
                            messages
                                .push(ToolMessage::with_call(segment, id(call), name(call)).into());
                        }
                    }
                    pending.clear();
                }
            }
            "tool_call" => {
                seen_user = true;
                let native_calls: Vec<_> = if tool_calls.is_empty() {
                    serde_json::from_str::<Vec<Value>>(&content)
                        .unwrap_or_default()
                        .iter()
                        .filter_map(Value::as_object)
                        .map(normalized_call)
                        .collect()
                } else {
                    tool_calls.iter().map(normalized_call).collect()
                };
                // Only adjacent calls belong to the same assistant message.
                // A tool response ends its round even without assistant text
                // or another human message before the next group of calls.
                let target = messages.last_mut().filter(|m| m.role == AIMessage::ROLE);
                if let Some(target) = target {
                    target.tool_calls.extend(native_calls.iter().cloned());
                } else {
                    let mut assistant = AIMessage::new("");
                    assistant.tool_calls = native_calls.clone();
                    messages.push(assistant.into());
                }
                pending.extend(native_calls);
            }
            _ => {
                seen_user = true;
                messages.push(HumanMessage::new(content.into_owned()).into());
            }
        }
    }
    attach_inline_system(&mut messages, &mut inline);
    flush_pending_calls(&mut messages, &mut pending);
    if !seen_user {
        flush_head(&mut messages, &mut head);
    }
    Ok((messages, loaded))
}
