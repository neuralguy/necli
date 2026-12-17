use crate::core::{model_mapper::truthy, models::session::Message};
use indexmap::IndexMap;
use serde_json::Value;

pub fn sync_image_descriptions<'a>(
    messages: impl IntoIterator<Item = &'a mut Message>,
    descriptions: &IndexMap<String, String>,
) -> Result<bool, String> {
    let mut updated = false;
    for message in messages {
        let mut attachments = message.attachments()?;
        let mut changed = false;
        for item in &mut attachments {
            if !item.get("is_image").is_some_and(truthy) {
                continue;
            }
            let path = item.get("path").and_then(Value::as_str).unwrap_or_default();
            if let Some(description) = descriptions.get(path).filter(|s| !s.is_empty()) {
                if item.get("description").and_then(Value::as_str) != Some(description.as_str()) {
                    item["description"] = description.clone().into();
                    changed = true;
                }
            }
        }
        if changed {
            // Active messages may already have a lazy persisted payload.
            // Materialize only such an edited message, never unchanged ones.
            message.set_attachments(attachments)?;
            updated = true;
        }
    }
    Ok(updated)
}

fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

pub fn append_attachment_context(text: &str, attachments: &[Value]) -> Result<String, String> {
    let mut parts = vec![];
    if !text.is_empty() {
        parts.push(text.to_owned());
    }
    for item in attachments {
        if !item.is_object() || !item.get("uploaded_file").is_some_and(truthy) {
            continue;
        }
        let name = escape(item["name"].as_str().ok_or("missing attachment name")?);
        if item.get("path").is_some() && !item.get("is_image").is_some_and(truthy) {
            let path = escape(item["path"].as_str().ok_or("missing attachment path")?);
            parts.push(format!(r#"<attachment name="{name}" path="{path}" />"#));
        } else if item.get("is_image").is_some_and(truthy) {
            parts.push(format!(r#"<attachment name="{name}" type="image" />"#));
        } else {
            parts.push(format!(
                "<attachment name=\"{name}\">\n{}\n</attachment>",
                item["text"].as_str().ok_or("missing attachment text")?
            ));
        }
    }
    Ok(parts.join("\n\n"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn only_attributes_are_escaped() {
        let attachments = [
            json!({"uploaded_file":true, "name":"a\"&'", "path":"<x>"}),
            json!({"uploaded_file":true,"name":"b","text":"<hi>"}),
        ];
        assert_eq!(append_attachment_context("ok",&attachments).unwrap(),
            "ok\n\n<attachment name=\"a&quot;&amp;&#x27;\" path=\"&lt;x&gt;\" />\n\n<attachment name=\"b\">\n<hi>\n</attachment>");
    }
}
