//! Single envelope and provenance for NeCLI-generated model-visible events.
use crate::core::models::provider_messages::HumanMessage;
use serde_json::json;

pub const EVENT_PREFIX: &str = "[NECLI EVENT: ";
pub const EVENT_SUFFIX: &str = "[END NECLI EVENT]";

pub fn format_runtime_event(kind: &str, content: &str) -> Result<String, String> {
    if kind.is_empty()
        || kind
            .bytes()
            .any(|b| !b.is_ascii_lowercase() && !b.is_ascii_digit() && b != b'_')
    {
        let repr = crate::core::model_mapper::string_repr(kind);
        return Err(format!("Invalid runtime event kind: {repr}"));
    }
    let content = content.trim();
    Ok(if content.is_empty() {
        format!("{EVENT_PREFIX}{kind}]\n{EVENT_SUFFIX}")
    } else {
        format!("{EVENT_PREFIX}{kind}]\n{content}\n{EVENT_SUFFIX}")
    })
}

pub fn is_runtime_event(content: &str) -> bool {
    content.starts_with(EVENT_PREFIX) && content.contains(EVENT_SUFFIX)
}

pub fn runtime_user_message(kind: &str, content: &str) -> Result<HumanMessage, String> {
    let mut message = HumanMessage::new(format_runtime_event(kind, content)?);
    message
        .additional_kwargs
        .insert("synthetic".into(), true.into());
    message.additional_kwargs.insert(
        "origin".into(),
        json!({"kind": "necli-runtime-event", "event": kind}),
    );
    Ok(message)
}

pub fn event_user_message(content: &str) -> Result<HumanMessage, String> {
    if !is_runtime_event(content) {
        return Err("Not a NeCLI runtime event".into());
    }
    let mut message = HumanMessage::new(content);
    message
        .additional_kwargs
        .insert("synthetic".into(), true.into());
    message
        .additional_kwargs
        .insert("origin".into(), json!({"kind": "necli-runtime-event"}));
    Ok(message)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn validates_kind_and_marks_synthetic_origin() {
        assert_eq!(
            format_runtime_event("", "").unwrap_err(),
            "Invalid runtime event kind: ''"
        );
        assert!(format_runtime_event("no-space", "").is_err());
        let msg = runtime_user_message("example_1", "  \n  ").unwrap();
        assert_eq!(msg.content, "[NECLI EVENT: example_1]\n[END NECLI EVENT]");
        assert_eq!(msg.additional_kwargs["origin"]["event"], "example_1");
        let body = format!("{} extra", msg.content.as_str().unwrap());
        let restored = event_user_message(&body).unwrap();
        assert_eq!(
            restored.additional_kwargs["origin"],
            json!({"kind": "necli-runtime-event"})
        );
        assert!(event_user_message("ordinary user input").is_err());
    }
}
