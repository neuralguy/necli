use crate::core::models::provider_messages::BaseMessage;
use serde_json::{json, Value};
use std::path::PathBuf;

pub const IMAGE_DELETED: &str = "<image_deleted/>";

pub struct ImageDescription {
    pub text: String,
    pub deleted: Vec<PathBuf>,
}

pub(crate) fn retain_available_images(paths: &mut Vec<PathBuf>, parts: &[Value]) -> Vec<PathBuf> {
    let mut deleted = Vec::new();
    let mut parts = parts.iter();
    paths.retain(|path| {
        if parts
            .next()
            .is_some_and(|part| part["text"] == IMAGE_DELETED)
        {
            deleted.push(path.clone());
            false
        } else {
            true
        }
    });
    deleted
}

/// Build neutral multimodal content through the supplied image acquisition boundary.
pub fn _build_multimodal_content<P, E>(
    text: &str,
    image_paths: &[P],
    read_images: impl FnOnce(&[P]) -> Result<Vec<Value>, E>,
) -> Result<Vec<Value>, E> {
    let mut parts = vec![];
    if !text.is_empty() {
        parts.push(json!({"type": "text", "text": text}));
    }
    parts.extend(read_images(image_paths)?);
    Ok(parts)
}

pub fn replace_images_with_text(messages: &mut [BaseMessage], replacement: &str) -> bool {
    let mut replaced = false;
    for message in messages {
        let Some(content) = message.content.as_array_mut() else {
            continue;
        };
        let old_len = content.len();
        content.retain(|part| part.get("type").and_then(Value::as_str) != Some("image_url"));
        if content.len() == old_len {
            continue;
        }
        content.push(json!({"type": "text", "text": replacement}));
        replaced = true;
    }
    replaced
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn image_fallback_is_appended_once_per_message() {
        let parts = _build_multimodal_content("hi", &["a", "b"], |paths| {
            Ok::<_, ()>(
                paths
                    .iter()
                    .map(|p| json!({"type":"image_url", "path":p}))
                    .collect(),
            )
        })
        .unwrap();
        let mut messages = [BaseMessage {
            content: Value::Array(parts),
            ..Default::default()
        }];
        assert!(replace_images_with_text(&mut messages, "missing"));
        assert_eq!(
            messages[0].content,
            json!([{"type":"text","text":"hi"},{"type":"text","text":"missing"}])
        );
        assert!(!replace_images_with_text(&mut messages, "again"));
    }
}
