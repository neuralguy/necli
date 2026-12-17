//! Frankenstein Bot API input boundary. The bridge keeps its injectable API and
//! domain callbacks; no endpoint here constructs a URL or sends raw HTTP.
use super::{
    bridge::TelegramApi,
    request::{invalid, params},
    rich_delivery::TelegramError,
    transport::result,
};
use frankenstein::{
    client_reqwest::Bot,
    methods::{DeleteWebhookParams, GetFileParams, GetUpdatesParams},
    types::AllowedUpdate,
    AsyncTelegramApi, Error,
};
use serde_json::Value;

pub(super) async fn call(bot: &Bot, method: &str, body: Value) -> Result<Value, Error> {
    match method {
        "getMe" => result(bot.get_me().await?),
        "deleteWebhook" => {
            let parameters: DeleteWebhookParams = params(body)?;
            result(bot.delete_webhook(&parameters).await?)
        }
        "getFile" => {
            let parameters: GetFileParams = params(body)?;
            result(bot.get_file(&parameters).await?)
        }
        "getUpdates" => {
            let parameters: GetUpdatesParams = params(body)?;
            result(bot.get_updates(&parameters).await?)
        }
        _ => Err(invalid("Unsupported Telegram input method")),
    }
}

fn poll_params(offset: Option<i64>) -> GetUpdatesParams {
    GetUpdatesParams {
        offset,
        limit: None,
        timeout: Some(10),
        allowed_updates: Some(vec![
            AllowedUpdate::CallbackQuery,
            AllowedUpdate::Message,
            AllowedUpdate::StoppedMessageGeneration,
        ]),
    }
}

pub(super) async fn poll(
    bot: &dyn TelegramApi,
    offset: &mut Option<i64>,
) -> Result<Vec<Value>, TelegramError> {
    let body = serde_json::to_value(poll_params(*offset))
        .map_err(|_| TelegramError::Api("Invalid Telegram polling parameters".into()))?;
    let batch = bot.call("getUpdates", body, vec![]).await?;
    take_batch(batch, offset)
}

/// Acknowledge *all* identifiable updates, even unknown kinds and other chats.
/// Never dispatch an unacknowledgeable record in a tight loop. A wholly
/// malformed response follows the polling worker's existing backoff path.
fn take_batch(batch: Value, offset: &mut Option<i64>) -> Result<Vec<Value>, TelegramError> {
    let invalid = || TelegramError::Network("Telegram returned an invalid updates response".into());
    let Value::Array(mut updates) = batch else {
        return Err(invalid());
    };
    if updates.is_empty() {
        return Ok(updates);
    }
    // After a week of inactivity Telegram may choose a new, lower update ID.
    // Only the IDs in this batch participate in the next acknowledgement.
    let mut next = None;
    updates.retain(|update| {
        let Some(id) = update["update_id"].as_i64() else {
            return false;
        };
        if id < 0 {
            return false;
        }
        let Some(after) = id.checked_add(1) else {
            return false;
        };
        next = next.max(Some(after));
        true
    });
    *offset = Some(next.ok_or_else(invalid)?);
    Ok(updates)
}

/// Carry the exact payload whose chat was checked into the bridge. In
/// particular, the tolerant decoder for older Telegram versions must never
/// authorize a callback's chat and then deliver a different message.
pub(super) enum Event {
    Message(Value),
    Callback(Value),
    Stopped(Value),
}

impl Event {
    pub(super) fn authorized(mut update: Value, chat_id: i64) -> Option<Self> {
        let fields = update.as_object_mut()?;
        let mut take = |key: &str| fields.remove(key).filter(|v| !v.is_null());
        let event = match (
            take("message"),
            take("callback_query"),
            take("stopped_message_generation"),
        ) {
            (Some(message), None, None) => Self::Message(message),
            (None, Some(callback), None) => Self::Callback(callback),
            (None, None, Some(stop)) => Self::Stopped(stop),
            _ => return None,
        };
        (event.message()["chat"]["id"].as_i64() == Some(chat_id)).then_some(event)
    }

    pub(super) fn message(&self) -> &Value {
        match self {
            Self::Message(message) | Self::Stopped(message) => message,
            Self::Callback(callback) => &callback["message"],
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn long_poll_and_discovery_use_distinct_typed_parameters() {
        let first = serde_json::to_value(poll_params(None)).unwrap();
        assert_eq!(
            first,
            json!({"timeout":10, "allowed_updates":["callback_query","message","stopped_message_generation"]})
        );
        assert_eq!(poll_params(Some(42)).offset, Some(42));
        let discovery: GetUpdatesParams = params(json!({})).unwrap();
        assert_eq!(serde_json::to_value(discovery).unwrap(), json!({}));
    }

    #[test]
    fn offset_survives_unknown_kinds_idle_reset_and_malformed_batches() {
        let mut offset = Some(5);
        let batch = take_batch(
            json!([
                {"update_id":-1,"message":{}},
                {"update_id":11,"unrecognized":{}},
                {"message":{}},
                {"update_id":7,"message":{}}
            ]),
            &mut offset,
        )
        .unwrap();
        assert_eq!(batch.len(), 2);
        assert_eq!(batch[0]["update_id"], 11);
        assert_eq!(batch[1]["update_id"], 7);
        assert_eq!(offset, Some(12));
        assert!(take_batch(json!([]), &mut offset).unwrap().is_empty());
        for malformed in [json!({}), json!([{}]), json!([{"update_id": -1}])] {
            assert!(matches!(
                take_batch(malformed, &mut offset),
                Err(TelegramError::Network(_))
            ));
            assert_eq!(offset, Some(12));
        }
        let reset = take_batch(json!([{"update_id": 2}]), &mut offset).unwrap();
        assert_eq!(reset.len(), 1);
        assert_eq!(offset, Some(3));
    }

    #[test]
    fn typed_rich_message_preserves_quotes_and_attachment_order() {
        use super::super::{
            attachments::message_files,
            rich_format::_adapt_rich_response,
            rich_input::{quote_context, rich_text},
        };
        use frankenstein::{response::MethodResponse, updates::Update};

        let incoming = json!({"ok":true,"result":[{"update_id":42,"message":{
            "message_id":19, "date":10, "chat":{"id":13,"type":"private"},
            "quote":{"text":"quoted","position":0,"rich_texts":[{"type":"italic","text":"quoted"}]},
            "rich_message":{"blocks":[{"type":"expandable_blockquote","blocks":[
                {"type":"heading","size":2,"text":"Overview"},
                {"type":"paragraph","text":[{"type":"bold","text":"nested"}]},
                {"type":"photo","photo":[
                    {"file_id":"small","file_unique_id":"L","width":40,"height":40},
                    {"file_id":"large","file_unique_id":"H","width":120,"height":120}
                ]},
                {"type":"document","document":{"file_id":"doc","file_unique_id":"D","file_name":"notes.txt"}}
            ]}]}
        }}]});
        let typed: MethodResponse<Vec<Update>> =
            serde_json::from_str(&incoming.to_string()).unwrap();
        let mut batch = result(typed).unwrap();
        _adapt_rich_response(&mut batch);
        let event = Event::authorized(batch[0].take(), 13).unwrap();
        let message = event.message();
        assert_eq!(
            rich_text(&message["rich_message"]),
            "## Overview\n\n**nested**"
        );
        assert_eq!(quote_context(&message["quote"]), "> *quoted*");
        assert_eq!(
            message_files(message),
            [
                ("photo".into(), "large".into(), None),
                ("document".into(), "doc".into(), Some("notes.txt".into())),
            ]
        );
    }

    #[test]
    fn only_the_authorized_event_is_dispatched() {
        let chat = json!({"id": -1009876543210_i64, "type":"supergroup"});
        let id = chat["id"].as_i64().unwrap();
        let message = json!({"chat":chat,"message_thread_id":21});
        for update in [
            json!({"message":message}),
            json!({"callback_query":{"message":message}}),
            json!({"stopped_message_generation":message}),
        ] {
            assert!(Event::authorized(update.clone(), 42).is_none());
            assert_eq!(Event::authorized(update, id).unwrap().message(), &message);
        }
        assert!(Event::authorized(
            json!({"callback_query":{"message":message},"message":{"chat":{"id":42}}}),
            id
        )
        .is_none());
        assert!(Event::authorized(
            json!({"message":message,"stopped_message_generation":message}),
            id
        )
        .is_none());
        assert!(Event::authorized(json!({"callback_query":{"id":"inline"}}), id).is_none());
    }
}
