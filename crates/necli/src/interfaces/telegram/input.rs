use super::{
    event_mirror::tr,
    keyboards::build_inline_keyboard,
    menu_state::{PendingInput, TelegramMenuState},
    view_helpers::escape_html,
};
use crate::interfaces::shared::localization::Localization;
use futures::future::BoxFuture;
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::{sync::Arc, time::Duration};
use tokio::sync::oneshot;
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum InputAction {
    Back,
    Text(String),
}
impl InputAction {
    pub const BACK: Self = Self::Back;
    pub fn text(self) -> Option<String> {
        match self {
            Self::Text(t) => Some(t),
            Self::Back => None,
        }
    }
}
pub trait InputBridge: Send + Sync {
    fn current_thread(&self) -> Option<i64>;
    fn send_immediate<'a>(
        &'a self,
        text: &'a str,
        markup: Value,
    ) -> BoxFuture<'a, Result<Option<i64>, String>>;
    fn send(&self, text: String, bypass_silent: bool);
    fn edit_message_text_by_id<'a>(
        &'a self,
        message_id: i64,
        text: &'a str,
    ) -> BoxFuture<'a, Result<(), String>>;
    fn delete_message(&self, message_id: i64) -> BoxFuture<'_, Result<(), String>>;
    fn download_document<'a>(
        &'a self,
        document: &'a Value,
    ) -> BoxFuture<'a, Result<Vec<u8>, String>>;
}
#[derive(Clone, Default)]
pub struct AskOptions {
    pub inline: bool,
    pub optional: bool,
    pub choices: Option<IndexMap<String, String>>,
    pub back_value: Option<InputAction>,
    pub delete_reply: bool,
    pub accept_text_file: bool,
}
struct ResetPending<'a> {
    state: &'a TelegramMenuState,
    id: u64,
}
impl Drop for ResetPending<'_> {
    fn drop(&mut self) {
        let mut data = self.state.data.lock();
        if data
            .pending
            .as_ref()
            .is_some_and(|pending| pending.id == self.id)
        {
            data.pending = None
        }
    }
}
pub async fn ask_value(
    hint_html: &str,
    bridge: &dyn InputBridge,
    state: &TelegramMenuState,
    l: &Localization<'_>,
    opts: AskOptions,
) -> Result<Option<InputAction>, String> {
    let (sender, receiver) = oneshot::channel();
    let mut pending = PendingInput::new(sender);
    pending.accepts_text = opts.choices.is_none();
    pending.accepts_text_file = opts.accept_text_file;
    pending.delete_reply = opts.delete_reply;
    pending.thread = bridge.current_thread().unwrap_or_default();
    let label = |key: &str| tr(Some(l), key, json!({}));
    let mut text = hint_html.to_string();
    if pending.accepts_text {
        text.push_str(&format!("\n\n<i>{}</i>", label("tgm.waiting_value")))
    }
    let mut markup = Value::Null;
    if opts.inline || opts.choices.is_some() {
        let prefix = format!("cfginput:{:016x}", rand::random::<u64>());
        let mut rows = vec![];
        if let Some(choices) = opts.choices {
            for (index, (value, choice)) in choices.into_iter().enumerate() {
                let callback = format!("{prefix}:{index}");
                pending
                    .callbacks
                    .insert(callback.clone(), Some(InputAction::Text(value)));
                rows.push(vec![(choice, callback)]);
            }
        }
        let back = format!("{prefix}:back");
        pending.callbacks.insert(back.clone(), opts.back_value);
        let mut row = vec![(label("tgm.back"), back)];
        if opts.optional {
            let skip = format!("{prefix}:skip");
            pending
                .callbacks
                .insert(skip.clone(), Some(InputAction::Text(String::new())));
            row.push((format!("↪ {}", label("tgm.settings_skip")), skip))
        }
        rows.push(row);
        markup = build_inline_keyboard(&rows);
    }
    let id = pending.id;
    if let Some(mut previous) = state.data.lock().pending.replace(pending) {
        previous.resolve(None);
    }
    let _reset = ResetPending { state, id };
    let Some(hint) = bridge.send_immediate(&text, markup).await? else {
        return Ok(None);
    };
    if let Some(pending) = state.data.lock().pending.as_mut().filter(|p| p.id == id) {
        pending.hint_message_id = Some(hint)
    }
    match tokio::time::timeout(Duration::from_secs(600), receiver).await {
        Ok(result) => Ok(result.unwrap_or_default()),
        Err(_) => {
            bridge.send(format!("<i>{}</i>", label("tgm.cancel_input")), true);
            Ok(None)
        }
    }
}
pub async fn text_listener(
    text: &str,
    bridge: Arc<dyn InputBridge>,
    state: &TelegramMenuState,
    l: &Localization<'_>,
    menu_button: bool,
    message_ids: &[i64],
) -> Result<bool, String> {
    let command = menu_button || text.starts_with('/');
    let (hint, delete) = {
        let mut data = state.data.lock();
        let Some(pending) = data.pending.as_mut().filter(|p| !p.done()) else {
            return Ok(false);
        };
        if bridge
            .current_thread()
            .is_some_and(|thread| thread != pending.thread)
        {
            return Ok(false);
        }
        if command {
            pending.resolve(None);
            (pending.hint_message_id, false)
        } else if pending.accepts_text {
            pending.resolve(Some(InputAction::Text(text.trim().into())));
            (None, pending.delete_reply)
        } else {
            return Ok(true);
        }
    };
    if let Some(id) = hint {
        let msg = format!("<i>{}</i>", tr(Some(l), "tgm.cancel_input", json!({})));
        let bridge = bridge.clone();
        state.spawn(async move { bridge.edit_message_text_by_id(id, &msg).await })?;
    }
    if delete {
        for &id in message_ids {
            let bridge = bridge.clone();
            state.spawn(async move { bridge.delete_message(id).await })?;
        }
    }
    Ok(!command)
}
pub async fn document_listener(
    document: &Value,
    bridge: &dyn InputBridge,
    state: &TelegramMenuState,
    l: &Localization<'_>,
) -> Result<bool, String> {
    let id = {
        let data = state.data.lock();
        let Some(pending) = data
            .pending
            .as_ref()
            .filter(|p| !p.done() && p.accepts_text_file)
        else {
            return Ok(false);
        };
        if bridge
            .current_thread()
            .is_some_and(|thread| thread != pending.thread)
        {
            return Ok(false);
        }
        pending.id
    };
    let label = |key: &str| escape_html(tr(Some(l), key, json!({})));
    if !document
        .get("file_name")
        .and_then(Value::as_str)
        .is_some_and(|name| name.to_lowercase().ends_with(".txt"))
    {
        bridge
            .send_immediate(&label("tgm.prompt_file_invalid"), Value::Null)
            .await?;
        return Ok(true);
    }
    let content = match bridge.download_document(document).await {
        Ok(content) => content,
        Err(error) => {
            state.diagnostics.record(
                "warning",
                "telegram.prompt_file.download_failed",
                "Не удалось загрузить файл промпта из Telegram",
                json!({"exception":error}).as_object().unwrap(),
            );
            bridge
                .send_immediate(&label("tgm.attachment_download_failed"), Value::Null)
                .await?;
            return Ok(true);
        }
    };
    let bytes = content
        .strip_prefix(&[0xEF, 0xBB, 0xBF])
        .unwrap_or(&content);
    let text = std::str::from_utf8(bytes).unwrap_or_default().trim();
    {
        let mut data = state.data.lock();
        let Some(pending) = data.pending.as_mut().filter(|p| p.id == id && !p.done()) else {
            return Ok(true);
        };
        if !text.is_empty() {
            pending.resolve(Some(InputAction::Text(text.into())));
            return Ok(true);
        }
    }
    bridge
        .send_immediate(&label("tgm.prompt_file_invalid"), Value::Null)
        .await?;
    Ok(true)
}
pub async fn input_sequence(
    prompts: &[String],
    bridge: &dyn InputBridge,
    state: &TelegramMenuState,
    l: &Localization<'_>,
) -> Result<Option<Vec<String>>, String> {
    let mut answers = vec![];
    for prompt in prompts {
        let Some(InputAction::Text(raw)) =
            ask_value(prompt, bridge, state, l, AskOptions::default()).await?
        else {
            return Ok(None);
        };
        answers.push(raw.trim().into());
    }
    Ok(Some(answers))
}
