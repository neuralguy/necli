use super::runtime_events::format_runtime_event;
use serde_json::Value;
use std::sync::LazyLock;

pub static REASONING_LIMIT_CONTINUATION: LazyLock<String> = LazyLock::new(|| {
    format_runtime_event(
        "reasoning_limit",
        "You've spent too long thinking. Stop analyzing and take the next concrete action.",
    )
    .unwrap()
});
pub static OUTPUT_LIMIT_CONTINUATION: LazyLock<String> = LazyLock::new(|| {
    format_runtime_event(
    "output_limit",
    concat!(
        "The previous response reached its output limit. Continue with the next concrete action without repeating earlier reasoning. ",
        "Do not try to write one huge file in a single call: if it does not fit the limit, create it with a shorter initial version and extend it with patches over several attempts"
    ),
).unwrap()
});
pub static FINISH_REQUIRED_CONTINUATION: LazyLock<String> = LazyLock::new(|| {
    format_runtime_event(
    "finish_required",
    concat!(
        "Continue executing the task or end the turn by calling finish. ",
        "If you already gave the answer in your previous response, call finish with no arguments ({}) and do not repeat the answer"
    ),
).unwrap()
});
pub static STOP_HOOK_CONTINUATION: LazyLock<String> = LazyLock::new(|| {
    format_runtime_event(
        "stop_hook",
        "The Stop hook blocked completion. Continue the current task",
    )
    .unwrap()
});

pub fn format_conversation_context(history: &Value) -> Result<String, String> {
    if let Some(text) = history.as_str() {
        return format_runtime_event("conversation_context", text);
    }
    let mut parts = Vec::new();
    for message in history
        .as_array()
        .ok_or("history must be a list or string")?
    {
        let content = message["content"]
            .as_str()
            .ok_or("missing message content")?;
        let role = message["role"].as_str().ok_or("missing message role")?;
        let n = content.chars().count();
        let body = if n > 2000 {
            let first: String = content.chars().take(1000).collect();
            let last: String = content.chars().skip(n - 500).collect();
            format!("{first}\n...(truncated)...\n{last}")
        } else {
            content.to_owned()
        };
        parts.push(format!("{}:\n{body}", role.to_uppercase()));
    }
    format_runtime_event("conversation_context", &parts.join("\n"))
}

pub fn build_stop_hook_continuation(block_reason: &str, context_text: &str) -> String {
    let prompt = [block_reason, context_text]
        .into_iter()
        .filter(|s| !s.trim().is_empty())
        .collect::<Vec<_>>()
        .join("\n\n");
    if prompt.is_empty() {
        return STOP_HOOK_CONTINUATION.clone();
    }
    format_runtime_event("stop_hook", &prompt).unwrap()
}

pub fn format_background_results(outputs: &[String]) -> String {
    format_runtime_event("background_work_finished", &outputs.join("\n---\n")).unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn unicode_truncation_not_byte_truncation() {
        let value = json!([{"role":"user","content":"🦀".repeat(2001)}]);
        let text = format_conversation_context(&value).unwrap();
        assert_eq!(text.matches('🦀').count(), 1500);
        assert!(text.contains("USER:\n"));
        assert!(text.contains("\n...(truncated)...\n"));
        assert_eq!(
            build_stop_hook_continuation(" ", ""),
            *STOP_HOOK_CONTINUATION
        );
    }
}
