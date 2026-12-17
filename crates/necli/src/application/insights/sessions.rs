use crate::{
    application::sessions::{service::SessionService, session::Session},
    core::{
        model_mapper::{value_text, truthy},
        models::{primitives::JsonMap, session::Message},
    },
};
use serde_json::Value;

pub struct LoadedSession {
    pub meta: JsonMap,
    pub session: Session,
}

pub fn load_all_sessions(sessions: &SessionService) -> Result<Vec<LoadedSession>, String> {
    let mut loaded = vec![];
    for meta in sessions.list_sessions(0, false)? {
        let id = meta
            .get("id")
            .and_then(Value::as_str)
            .ok_or("Missing session ID")?;
        if let Some(session) = sessions.load(id)? {
            loaded.push(LoadedSession { meta, session })
        }
    }
    Ok(loaded)
}
pub(super) fn call_names(message: &Message) -> Result<Vec<String>, String> {
    let mut calls = message.tool_calls()?;
    if calls.is_empty() {
        if let Ok(Value::Array(raw)) = serde_json::from_str::<Value>(&message.content()?) {
            calls = raw
                .into_iter()
                .filter_map(|v| match v {
                    Value::Object(m) => Some(m),
                    _ => None,
                })
                .collect()
        }
    }
    Ok(calls
        .iter()
        .filter_map(|m| m.get("name"))
        .map(|v| value_text(v).trim().to_owned())
        .filter(|s| !s.is_empty())
        .collect())
}
fn prefix(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}
pub fn build_transcript(loaded: &[LoadedSession]) -> Result<String, String> {
    let mut blocks = Vec::new();
    for item in loaded {
        let id = prefix(
            item.meta
                .get("id")
                .and_then(Value::as_str)
                .unwrap_or_default(),
            12,
        );
        let title = item
            .meta
            .get("title")
            .filter(|v| truthy(v))
            .map(value_text)
            .unwrap_or_else(|| "(no title)".into());
        let mut lines = vec![format!("### SESSION {id} — {title}")];
        for message in &item.session.messages {
            match message.role.as_str() {
                "user" | "assistant" => {
                    let text = message
                        .content()?
                        .split_whitespace()
                        .collect::<Vec<_>>()
                        .join(" ");
                    if message.role == "user" {
                        lines.push(format!("USER: {}", prefix(&text, 1200)))
                    } else if !text.is_empty() {
                        lines.push(format!("AGENT: {}", prefix(&text, 800)))
                    }
                }
                "tool_call" => {
                    let mut names = call_names(message)?;
                    names.truncate(12);
                    if !names.is_empty() {
                        lines.push(format!("TOOLS: {}", names.join(", ")))
                    }
                }
                "tool_result" => {
                    let content = message.content()?;
                    let first = content.trim().split('\n').next().unwrap_or_default();
                    lines.push(format!("RESULT: {}", prefix(first, 200)))
                }
                _ => {}
            }
        }
        blocks.push(lines.join("\n"));
    }
    blocks.reverse();
    let mut transcript = blocks.join("\n\n");
    let count = transcript.chars().count();
    if count > 1_000_000 {
        transcript = format!(
            "…(old sessions truncated)…\n{}",
            transcript
                .chars()
                .skip(count - 1_000_000)
                .collect::<String>()
        )
    }
    Ok(transcript)
}
