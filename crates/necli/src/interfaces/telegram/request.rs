//! Translate the bridge's injectable requests into typed Frankenstein calls.
//! Delivery policy (including rich fallback and retries) stays in the bridge.
use super::{bridge::Upload, transport::result};
use frankenstein::{
    client_reqwest::Bot, input_file::FileUpload, AsyncTelegramApi, Error, ParseMode,
};
use serde::{de::DeserializeOwned, Serialize};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fs,
    io::Write,
    path::{Path, PathBuf},
};
use tempfile::TempDir;

pub(super) fn invalid(reason: &'static str) -> Error {
    // Parameter errors can contain arbitrary chat content; don't log the input.
    Error::JsonEncode {
        source: serde::ser::Error::custom(reason),
        input: "<redacted>".into(),
    }
}

pub(super) fn params<T: DeserializeOwned>(body: Value) -> Result<T, Error> {
    serde_json::from_value(body).map_err(|_| invalid("Invalid Telegram request parameters"))
}

/// Frankenstein accepts paths rather than buffers. Stage only the exact bytes
/// already selected by the bridge, never an arbitrary path supplied in JSON.
/// The guard remains alive across the SDK call and drops on cancellation too.
#[derive(Default)]
struct Uploads {
    _directory: Option<TempDir>,
    paths: HashMap<String, PathBuf>,
}

impl Uploads {
    fn stage(files: Vec<Upload>) -> Result<Self, Error> {
        let mut builder = tempfile::Builder::new();
        builder.prefix("necli-telegram-");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            builder.permissions(fs::Permissions::from_mode(0o700));
        }
        let directory = builder.tempdir().map_err(Error::ReadFile)?;
        let mut paths = HashMap::new();
        for (index, file) in files.into_iter().enumerate() {
            let name = &file.filename;
            if Path::new(name).file_name() != Some(name.as_ref())
                || name.contains('\\')
                || name.chars().any(char::is_control)
                || (cfg!(windows) && name.contains(':'))
                || file.field.is_empty()
                || paths.contains_key(&file.field)
            {
                return Err(invalid("Invalid Telegram upload name"));
            }
            // Keep the original basename even for duplicate names in an album.
            let folder = directory.path().join(index.to_string());
            fs::create_dir(&folder).map_err(Error::ReadFile)?;
            let path = folder.join(name);
            let mut options = fs::OpenOptions::new();
            options.write(true).create_new(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                options.mode(0o600);
            }
            options
                .open(&path)
                .and_then(|mut out| out.write_all(&file.content))
                .map_err(Error::ReadFile)?;
            paths.insert(file.field, path);
        }
        Ok(Self {
            _directory: Some(directory),
            paths,
        })
    }

    fn bind(&mut self, value: &mut Value) -> Result<(), Error> {
        match value {
            Value::Array(values) => {
                for item in values {
                    self.bind(item)?;
                }
            }
            Value::Object(fields) => {
                for (key, item) in fields {
                    if key == "path" {
                        return Err(invalid("Telegram uploads require an explicit attachment"));
                    }
                    if matches!(
                        key.as_str(),
                        "media" | "document" | "photo" | "thumbnail" | "cover"
                    ) {
                        if let Some(id) = item.as_str().and_then(|s| s.strip_prefix("attach://")) {
                            let path = self
                                .paths
                                .remove(id)
                                .ok_or_else(|| invalid("Missing Telegram attachment"))?;
                            *item = serde_json::to_value(FileUpload::from(path))
                                .map_err(|_| invalid("Invalid Telegram upload path"))?;
                            continue;
                        }
                    }
                    self.bind(item)?;
                }
            }
            _ => {}
        }
        Ok(())
    }

    fn media<T: DeserializeOwned + Serialize>(&mut self, body: Value) -> Result<T, Error> {
        let request: T = params(body)?;
        // Validate the canonical SDK representation: serde can also deserialize
        // an InputFile from a positional sequence, not just {"path": ...}.
        let mut canonical = serde_json::to_value(&request)
            .map_err(|_| invalid("Invalid Telegram media parameters"))?;
        let has_uploads = !self.paths.is_empty();
        self.bind(&mut canonical)?;
        if !self.paths.is_empty() {
            return Err(invalid("Unused Telegram attachment"));
        }
        if has_uploads {
            params(canonical)
        } else {
            Ok(request)
        }
    }
}

pub(super) async fn call(
    bot: &Bot,
    method: &str,
    mut body: Value,
    files: Vec<Upload>,
) -> Result<Value, Error> {
    let fields = body
        .as_object_mut()
        .ok_or_else(|| invalid("Invalid Telegram request body"))?;
    fields.retain(|_, value| !value.is_null());
    if matches!(
        method,
        "sendMessage" | "editMessageText" | "sendPhoto" | "sendDocument"
    ) && !fields.contains_key("rich_message")
        && !fields.contains_key("parse_mode")
    {
        fields.insert("parse_mode".into(), ParseMode::Html.to_str().into());
    }
    if let Some(disabled) = fields.remove("disable_web_page_preview") {
        fields
            .entry("link_preview_options")
            .or_insert_with(|| json!({"is_disabled":disabled}));
    }
    let mut uploads = if files.is_empty() {
        Uploads::default()
    } else {
        match method {
            "sendPhoto" | "sendDocument" => {
                let key = if method == "sendPhoto" {
                    "photo"
                } else {
                    "document"
                };
                fields
                    .entry(key)
                    .or_insert_with(|| format!("attach://{key}").into());
            }
            "sendRichMessage"
            | "sendRichMessageDraft"
            | "editMessageText"
            | "editMessageMedia"
            | "sendMediaGroup" => {}
            _ => return Err(invalid("Unexpected Telegram attachment")),
        }
        tokio::task::spawn_blocking(move || Uploads::stage(files))
            .await
            .map_err(|_| invalid("Could not stage Telegram uploads"))??
    };

    match method {
        "sendMessage" => result(bot.send_message(&params(body)?).await?),
        "sendRichMessage" => result(bot.send_rich_message(&uploads.media(body)?).await?),
        "sendRichMessageDraft" => result(bot.send_rich_message_draft(&uploads.media(body)?).await?),
        "sendPhoto" => result(bot.send_photo(&uploads.media(body)?).await?),
        "sendDocument" => result(bot.send_document(&uploads.media(body)?).await?),
        "sendMediaGroup" => result(bot.send_media_group(&uploads.media(body)?).await?),
        "editMessageText" => result(bot.edit_message_text(&uploads.media(body)?).await?),
        "editMessageMedia" => result(bot.edit_message_media(&uploads.media(body)?).await?),
        "editMessageReplyMarkup" => result(bot.edit_message_reply_markup(&params(body)?).await?),
        "answerCallbackQuery" => result(bot.answer_callback_query(&params(body)?).await?),
        "pinChatMessage" => result(bot.pin_chat_message(&params(body)?).await?),
        "deleteMessage" => result(bot.delete_message(&params(body)?).await?),
        "sendChatAction" => result(bot.send_chat_action(&params(body)?).await?),
        "setMyCommands" => result(bot.set_my_commands(&params(body)?).await?),
        "createForumTopic" => result(bot.create_forum_topic(&params(body)?).await?),
        "editForumTopic" => result(bot.edit_forum_topic(&params(body)?).await?),
        "deleteForumTopic" => result(bot.delete_forum_topic(&params(body)?).await?),
        _ => Err(invalid("Unsupported Telegram method")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use frankenstein::methods::{
        SendPhotoParams, SendRichMessageDraftParams, SendRichMessageParams,
    };

    #[tokio::test]
    async fn staged_album_keeps_duplicate_basenames_private_and_cleans_up_on_cancel() {
        let uploads = Uploads::stage(vec![
            Upload::new("one", "фото 1.png", vec![0, 1]),
            Upload::new("two", "фото 1.png", vec![255, 2]),
        ])
        .unwrap();
        let dir = uploads._directory.as_ref().unwrap().path().to_owned();
        assert_ne!(uploads.paths["one"], uploads.paths["two"]);
        for (key, bytes) in [("one", [0, 1]), ("two", [255, 2])] {
            let path = &uploads.paths[key];
            assert_eq!(path.file_name().unwrap(), "фото 1.png");
            assert_eq!(fs::read(path).unwrap(), bytes);
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                assert_eq!(dir.metadata().unwrap().permissions().mode() & 0o077, 0);
                assert_eq!(path.metadata().unwrap().permissions().mode() & 0o077, 0);
            }
        }
        let task = tokio::spawn(async move {
            let _guard = uploads;
            std::future::pending::<()>().await;
        });
        tokio::task::yield_now().await;
        task.abort();
        assert!(task.await.unwrap_err().is_cancelled());
        assert!(!dir.exists());
    }

    #[test]
    fn only_explicit_safe_uploads_are_accepted() {
        for name in ["", ".", "..", "../bad", "/bad", "sub/file", "a\\b", "a\nb"] {
            assert!(Uploads::stage(vec![Upload::new("photo", name, vec![])]).is_err());
        }
        for photo in [
            json!({"path":"not-an-upload"}),
            json!(["not-an-upload"]),
            json!("attach://missing"),
        ] {
            assert!(Uploads::default()
                .media::<SendPhotoParams>(json!({"chat_id":1,"photo":photo}))
                .is_err());
        }
        let forged = json!({"chat_id":1,"rich_message":{"html":"<p>photo</p>",
            "media":[{"id":"photo","media":{"type":"photo","media":{"path":"not-an-upload"}}}]}});
        assert!(Uploads::default()
            .media::<SendRichMessageParams>(forged)
            .is_err());
        let file = Upload::new("photo", "file.jpg", vec![]);
        assert!(Uploads::stage(vec![file.clone(), file.clone()]).is_err());
        assert!(Uploads::stage(vec![file])
            .unwrap()
            .media::<SendPhotoParams>(json!({"chat_id":1, "photo":"cached"}))
            .is_err());
    }

    #[test]
    fn rich_media_keeps_cached_ids_and_never_treats_caption_or_button_as_a_file() {
        let mut files =
            Uploads::stage(vec![Upload::new("record", "data.json", vec![0, 255])]).unwrap();
        let path = files.paths["record"].clone();
        let body = json!({
            "chat_id":-1001234567890_i64, "message_thread_id":7,
            "rich_message":{
                "html":"attach://record", "skip_entity_detection":true,
                "media":[
                    {"id":"record","media":{"type":"document","media":"attach://record","caption":"attach://record"}},
                    {"id":"image","media":{"type":"photo","media":"cached"}}
                ]
            },
            "reply_parameters":{"message_id":19},
            "reply_markup":{"inline_keyboard":[[{"text":"attach://record","callback_data":"open"}]]}
        });
        let typed: SendRichMessageParams = files.media(body.clone()).unwrap();
        let mut expected = body;
        expected["rich_message"]["media"][0]["media"]["media"] = json!({"path":path});
        assert_eq!(serde_json::to_value(typed).unwrap(), expected);
    }

    #[test]
    fn draft_keeps_large_ids_thinking_blocks_and_explicit_stop_flags() {
        for can_stop in [true, false] {
            let body = json!({"chat_id":12345678901_i64,"draft_id":9_000_000_000_i64,
                "rich_message":{"blocks":[{"type":"thinking","text":"Думаю…"}],"skip_entity_detection":true},
                "can_stop":can_stop,"keep_on_stop":can_stop});
            let typed: SendRichMessageDraftParams = Uploads::default().media(body.clone()).unwrap();
            assert_eq!(serde_json::to_value(typed).unwrap(), body);
        }
    }
}
