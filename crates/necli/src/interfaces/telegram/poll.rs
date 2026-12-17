//! A poll owns its pending questions and any custom replies, never a global listener.
use super::{
    bridge::TelegramBridge,
    constants::BUTTON_LABEL_LIMIT,
    input::{ask_value, AskOptions, InputAction},
    keyboards::build_inline_keyboard,
    menu_state::TelegramMenuState,
    view_helpers::{clip, escape_html},
};
use crate::core::{
    models::interaction::{PollAnswer, PollRequest, PollStep},
    ports::interaction::UserInteractionPort,
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, HashMap},
    sync::Arc,
    time::Duration,
};
use tokio::{sync::oneshot, task::AbortHandle, time::timeout};
pub const STEP_TIMEOUT: Duration = Duration::from_secs(300);
pub const WAIT_MARGIN: Duration = Duration::from_secs(30);
pub const CANCELLED: &str = "(отменено)";
pub const SKIPPED: &str = "(пропущено)";

struct PendingPoll {
    future: Option<oneshot::Sender<Vec<String>>>,
    step: PollStep,
    step_info: String,
    message_id: Option<i64>,
    checked: BTreeSet<usize>,
    custom: Option<AbortHandle>,
}
impl Drop for PendingPoll {
    fn drop(&mut self) {
        if let Some(task) = self.custom.take() {
            task.abort()
        }
    }
}
#[derive(Default)]
struct State {
    pending: HashMap<String, PendingPoll>,
    sequence: u64,
    closed: bool,
}
#[derive(Clone)]
pub struct TelegramPollInteraction {
    pub bridge: TelegramBridge,
    pub menu: TelegramMenuState,
    state: Arc<Mutex<State>>,
    pub step_timeout: Duration,
}
struct ResetStep<'a>(&'a TelegramPollInteraction, String);
impl Drop for ResetStep<'_> {
    fn drop(&mut self) {
        self.0.state.lock().pending.remove(&self.1);
    }
}
impl TelegramPollInteraction {
    pub fn new(bridge: TelegramBridge, state: TelegramMenuState) -> Self {
        Self {
            bridge,
            menu: state,
            state: Default::default(),
            step_timeout: STEP_TIMEOUT,
        }
    }
    pub fn has_pending(&self) -> bool {
        !self.state.lock().pending.is_empty()
    }
    pub fn _poll_text(
        &self,
        question: &str,
        step_info: &str,
        multiple: bool,
        checked_count: usize,
    ) -> String {
        let mut header = format!("📊 <b>{}</b>", escape_html(question));
        if !step_info.is_empty() {
            header.push_str(&format!(" <i>({})</i>", escape_html(step_info)))
        }
        let mut hint = self.bridge.t(if multiple {
            "tgm.poll_multi"
        } else {
            "tgm.poll_pick"
        });
        if multiple && checked_count != 0 {
            hint.push_str(&format!(
                " · {}",
                self.bridge
                    .translate("tgm.poll_selected", json!({"n":checked_count}))
            ))
        }
        format!("{header}\n<i>{hint}</i>")
    }
    pub fn _poll_keyboard(
        &self,
        id: &str,
        options: &[String],
        multiple: bool,
        checked: &BTreeSet<usize>,
    ) -> Value {
        let mut rows = vec![];
        for (index, option) in options.iter().enumerate() {
            let mark = if !multiple {
                "💬"
            } else if checked.contains(&index) {
                "✅"
            } else {
                "⬜"
            };
            rows.push(vec![(
                format!("{mark} {}", clip(option, BUTTON_LABEL_LIMIT)),
                format!("poll:{id}:opt:{index}"),
            )])
        }
        let mut service = vec![(
            self.bridge.t("tgm.poll_custom"),
            format!("poll:{id}:custom"),
        )];
        if multiple {
            service.push((self.bridge.t("tgm.poll_done"), format!("poll:{id}:done")))
        }
        rows.push(service);
        rows.push(vec![(
            self.bridge.t("tgm.poll_cancel"),
            format!("poll:{id}:cancel"),
        )]);
        build_inline_keyboard(&rows)
    }
    fn text(&self, p: &PendingPoll) -> String {
        self._poll_text(
            &p.step.question,
            &p.step_info,
            p.step.multiple,
            p.checked.len(),
        )
    }
    fn markup(&self, id: &str, p: &PendingPoll) -> Value {
        self._poll_keyboard(id, &p.step.options, p.step.multiple, &p.checked)
    }
    async fn _note_final(&self, p: &PendingPoll, suffix: String) {
        if let Some(message) = p.message_id {
            self.bridge
                .edit_message_text_by_id(
                    message,
                    &format!("{}\n\n{suffix}", self.text(p)),
                    Value::Null,
                    true,
                )
                .await;
        }
    }
    async fn _settle(&self, id: &str, answers: Vec<String>, cb: Option<&Value>) {
        let Some(mut pending) = self.state.lock().pending.remove(id) else {
            return;
        };
        let shown = answers.join(", ");
        if let Some(tx) = pending.future.take() {
            let _ = tx.send(answers);
        }
        if let Some(task) = pending.custom.take() {
            task.abort();
            tokio::task::yield_now().await
        }
        if let Some(cb) = cb {
            self.bridge.answer_callback(cb, "", false).await
        }
        self._note_final(
            &pending,
            self.bridge
                .translate("tgm.poll_answered", json!({"answer":escape_html(shown)})),
        )
        .await
    }
    async fn _run_step(
        &self,
        step: &PollStep,
        step_info: String,
    ) -> Result<(Vec<String>, bool), String> {
        let (tx, rx) = oneshot::channel();
        let pending = PendingPoll {
            future: Some(tx),
            step: step.clone(),
            step_info,
            message_id: None,
            checked: Default::default(),
            custom: None,
        };
        let (id, text, markup) = {
            let mut state = self.state.lock();
            if state.closed {
                return Err("Telegram poll interaction is closed".into());
            }
            state.sequence += 1;
            let id = state.sequence.to_string();
            let text = self.text(&pending);
            let markup = self.markup(&id, &pending);
            state.pending.insert(id.clone(), pending);
            (id, text, markup)
        };
        let _reset = ResetStep(self, id.clone());
        let Some(message_id) = self.bridge.send_immediate(&text, markup, true).await? else {
            return Ok((vec![SKIPPED.into()], true));
        };
        if let Some(pending) = self.state.lock().pending.get_mut(&id) {
            pending.message_id = Some(message_id)
        }
        match timeout(self.step_timeout, rx).await {
            Ok(Ok(selections)) => Ok((selections, false)),
            Ok(Err(_)) => Err("Telegram poll interaction is closed".into()),
            Err(_) => {
                let pending = self.state.lock().pending.remove(&id);
                if let Some(mut pending) = pending {
                    if let Some(task) = pending.custom.take() {
                        task.abort();
                        tokio::task::yield_now().await
                    }
                    self._note_final(
                        &pending,
                        format!("<i>{}</i>", self.bridge.t("tgm.poll_skipped")),
                    )
                    .await
                }
                Ok((vec![SKIPPED.into()], true))
            }
        }
    }
    pub async fn poll(&self, request: PollRequest) -> Result<Vec<PollAnswer>, String> {
        if self.state.lock().closed {
            return Err("Telegram poll interaction is closed".into());
        }
        let mut answers = vec![];
        let n = request.steps.len();
        for (index, step) in request.steps.iter().enumerate() {
            let info = if n > 1 {
                format!("{}/{n}", index + 1)
            } else {
                String::new()
            };
            let (selections, timed_out) = self._run_step(step, info).await?;
            answers.push(PollAnswer {
                question: step.question.clone(),
                selections,
            });
            if timed_out {
                answers.extend(
                    request.steps[index + 1..]
                        .iter()
                        .map(|remaining| PollAnswer {
                            question: remaining.question.clone(),
                            selections: vec![SKIPPED.into()],
                        }),
                );
                break;
            }
        }
        Ok(answers)
    }
    async fn refresh(&self, id: &str) {
        let update = self
            .state
            .lock()
            .pending
            .get(id)
            .and_then(|p| Some((p.message_id?, self.text(p), self.markup(id, p))));
        if let Some((message, text, markup)) = update {
            self.bridge
                .edit_message_text_by_id(message, &text, markup, true)
                .await;
        }
    }
    pub async fn handle_callback(&self, data: &str, cb: &Value) -> Result<(), String> {
        let mut parts = data.split(':');
        let _ = parts.next();
        let id = parts.next().unwrap_or_default();
        let action = parts.next().unwrap_or_default();
        if !self.state.lock().pending.contains_key(id) {
            self.bridge
                .answer_callback(cb, &self.bridge.t("tgm.poll_stale"), false)
                .await;
            return Ok(());
        }
        match action {
            "opt" => {
                let index = parts
                    .next()
                    .and_then(|s| s.parse::<usize>().ok())
                    .ok_or("Invalid poll option")?;
                let answer = {
                    let mut state = self.state.lock();
                    let Some(p) = state.pending.get_mut(id) else {
                        return Ok(());
                    };
                    let option = p
                        .step
                        .options
                        .get(index)
                        .ok_or("Invalid poll option")?
                        .clone();
                    if p.step.multiple {
                        if !p.checked.remove(&index) {
                            p.checked.insert(index);
                        }
                        None
                    } else {
                        Some(option)
                    }
                };
                if let Some(answer) = answer {
                    self._settle(id, vec![answer], Some(cb)).await
                } else {
                    self.bridge.answer_callback(cb, "", false).await;
                    self.refresh(id).await
                }
            }
            "custom" => {
                self.bridge
                    .answer_callback(cb, &self.bridge.t("tgm.poll_type_answer"), false)
                    .await;
                let task = {
                    let mut state = self.state.lock();
                    let Some(p) = state.pending.get_mut(id) else {
                        return Ok(());
                    };
                    if let Some(old) = p.custom.take() {
                        old.abort()
                    }
                    let hint = format!("✏ <b>{}</b>", escape_html(&p.step.question));
                    let bridge = self.bridge.clone();
                    let menu = self.menu.clone();
                    let task = tokio::spawn(super::topics::inherit(async move {
                        ask_value(
                            &hint,
                            &bridge,
                            &menu,
                            &bridge.localization(),
                            AskOptions::default(),
                        )
                        .await
                    }));
                    p.custom = Some(task.abort_handle());
                    task
                };
                let task_id = task.id();
                let result = task.await;
                let answer = {
                    let mut state = self.state.lock();
                    let Some(p) = state.pending.get_mut(id) else {
                        return Ok(());
                    };
                    if p.custom.as_ref().is_none_or(|h| h.id() != task_id) {
                        return Ok(());
                    }
                    p.custom = None;
                    let raw = match result {
                        Err(e) if e.is_cancelled() => return Ok(()),
                        Err(e) => return Err(e.to_string()),
                        Ok(r) => r?,
                    };
                    let Some(InputAction::Text(text)) =
                        raw.filter(|r| matches!(r,InputAction::Text(t) if !t.is_empty()))
                    else {
                        return Ok(());
                    };
                    if p.step.multiple {
                        p.checked.insert(p.step.options.len());
                        p.step.options.push(text);
                        None
                    } else {
                        Some(text)
                    }
                };
                if let Some(answer) = answer {
                    self._settle(id, vec![answer], None).await
                } else {
                    self.refresh(id).await
                }
            }
            "done" => {
                let mut answers = {
                    let state = self.state.lock();
                    let Some(p) = state.pending.get(id) else {
                        return Ok(());
                    };
                    p.checked
                        .iter()
                        .map(|i| p.step.options[*i].clone())
                        .collect::<Vec<_>>()
                };
                if answers.is_empty() {
                    answers.push(SKIPPED.into())
                }
                self._settle(id, answers, Some(cb)).await
            }
            "cancel" => self._settle(id, vec![CANCELLED.into()], Some(cb)).await,
            _ => self.bridge.answer_callback(cb, "", false).await,
        }
        Ok(())
    }
    pub async fn close(&self) {
        let tasks = {
            let mut state = self.state.lock();
            state.closed = true;
            let tasks = state
                .pending
                .values()
                .filter_map(|p| p.custom.clone())
                .collect::<Vec<_>>();
            state.pending.clear();
            tasks
        };
        for task in tasks {
            while !task.is_finished() {
                tokio::task::yield_now().await
            }
        }
    }
}
impl UserInteractionPort for TelegramPollInteraction {
    fn poll(&self, request: PollRequest) -> BoxFuture<'_, Result<Vec<PollAnswer>, String>> {
        Box::pin(self.poll(request))
    }
}
