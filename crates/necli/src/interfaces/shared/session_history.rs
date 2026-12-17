use crate::{application::sessions::session::Session, core::models::session::Message};

pub type CompletedTask = (Message, Vec<Message>, String);

/// Return completed prompts, chronological messages and saved answers.
pub fn completed_tasks(session: &Session, limit: usize) -> Result<Vec<CompletedTask>, String> {
    completed_tasks_from(&session.messages, limit)
}

fn completed_tasks_from(history: &[Message], limit: usize) -> Result<Vec<CompletedTask>, String> {
    let mut tasks = Vec::new();
    let mut messages = Vec::new();
    let mut answer = String::new();
    let mut passed_tool_call = false;
    for message in history.iter().rev() {
        match message.role.as_str() {
            "tool_call" => passed_tool_call = true,
            "assistant"
                if !message.intermediate
                    && super::formatting::trim_whitespace(&answer).is_empty()
                    && !passed_tool_call
                    && message.tool_calls()?.is_empty() =>
            {
                // On a restored session the resident string is only a placeholder;
                // load message content lazily.
                answer = message.content()?;
            }
            "user" if !message.synthetic => {
                if !super::formatting::trim_whitespace(&answer).is_empty() {
                    let ordered = messages.iter().rev().copied().cloned().collect();
                    tasks.push((message.clone(), ordered, std::mem::take(&mut answer)));
                    if tasks.len() == limit {
                        break;
                    }
                }
                answer.clear();
                passed_tool_call = false;
                messages.clear();
                continue;
            }
            _ => {}
        }
        messages.push(message);
    }
    tasks.reverse();
    Ok(tasks)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn completed_task_requires_an_answer_after_tools() {
        let m = |role, s| Message::new(role, s);
        let history = vec![
            m("user", "first"),
            m("assistant", "final first"),
            m("user", "second"),
            m("assistant", "before tools"),
            m("tool_call", "read"),
            m("user", "third"),
            m("assistant", "third final"),
        ];
        let result = completed_tasks_from(&history, 10).unwrap();
        assert_eq!(
            result
                .iter()
                .map(|(m, _, a)| (m.content.as_str(), a.as_str()))
                .collect::<Vec<_>>(),
            [("first", "final first"), ("third", "third final")]
        );
        assert_eq!(
            completed_tasks_from(&history, 1).unwrap()[0].0.content,
            "third"
        );
    }

    #[test]
    fn archived_answers_participate_without_filling_resident_messages() {
        use crate::core::models::archive::ArchiveReference;
        use serde_json::json;
        use std::sync::Arc;
        let mut reply = Message::new("assistant", "");
        reply.archive_reference = Some(ArchiveReference::new(
            "s".into(),
            "reply".into(),
            Arc::new(|_, _| {
                Ok(json!({"content":"ответ", "tool_calls":[]})
                    .as_object()
                    .unwrap()
                    .clone())
            }),
        ));
        let mut tool = Message::new("assistant", "");
        tool.archive_reference = Some(ArchiveReference::new(
            "s".into(),
            "tool".into(),
            Arc::new(|_, _| {
                Ok(json!({"content":"not final", "tool_calls":[{"id":"x"}]})
                    .as_object()
                    .unwrap()
                    .clone())
            }),
        ));
        let history = [
            Message::new("user", "first"),
            reply,
            Message::new("user", "second"),
            tool,
        ];
        let tasks = completed_tasks_from(&history, 5).unwrap();
        assert_eq!(tasks.len(), 1);
        assert_eq!(tasks[0].0.content, "first");
        assert_eq!(tasks[0].2, "ответ");
        assert!(history[1].content.is_empty());
    }
    #[test]
    fn archived_read_errors_are_not_silently_reported_as_empty_history() {
        use crate::core::models::archive::ArchiveReference;
        use std::sync::Arc;
        let mut reply = Message::new("assistant", "");
        reply.archive_reference = Some(ArchiveReference::new(
            "s".into(),
            "reply".into(),
            Arc::new(|_, _| Err("missing archive payload".into())),
        ));
        assert_eq!(
            completed_tasks_from(&[reply], 5).unwrap_err(),
            "missing archive payload"
        );
    }
}
