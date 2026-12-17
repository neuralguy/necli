//! Serial agent queue. Claiming is synchronous so callers can immediately
//! distinguish a running input from one that still offers a cancel button.
use super::{clipboard_images::ClipboardMarker, localization::Localization};
use crate::core::{
    models::telegram::IncomingAttachment,
    ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::json;
use std::{collections::VecDeque, ops::Deref, sync::Arc};
use tokio::{
    sync::Notify,
    task::{AbortHandle, JoinHandle},
};

pub const KIND_USER: &str = "user";
pub const KIND_SLASH: &str = "slash";
pub const KIND_TELEGRAM: &str = "telegram";

#[derive(Default, Debug, Clone, PartialEq)]
pub struct QueueItem {
    pub kind: &'static str,
    pub text: String,
    pub source_message_id: Option<i64>,
    pub attachments: Vec<IncomingAttachment>,
    pub urgent: bool,
    pub interrupts_wait: bool,
    pub submitted_while_waiting: bool,
}
impl QueueItem {
    fn telegram(&self, id: i64) -> bool {
        self.kind == KIND_TELEGRAM && self.source_message_id == Some(id)
    }
}
pub type QueueFuture = BoxFuture<'static, Result<(), String>>;
pub type RunTurn = Arc<dyn Fn(Vec<String>, Vec<IncomingAttachment>) -> QueueFuture + Send + Sync>;
pub type RunSlash = Arc<dyn Fn(String) -> QueueFuture + Send + Sync>;
pub type IsWaiting = Arc<dyn Fn() -> bool + Send + Sync>;
pub type QueueErrorHandler = Arc<dyn Fn(&str) -> Result<(), String> + Send + Sync>;

#[derive(Default, Clone)]
pub struct QueueHooks {
    pub on_change: Option<Arc<dyn Fn() -> Result<(), String> + Send + Sync>>,
    pub run_telegram_turn: Option<RunTurn>,
    pub on_error: Option<QueueErrorHandler>,
    pub on_telegram_start: Option<Arc<dyn Fn(i64) -> QueueFuture + Send + Sync>>,
}
struct QueuedInput {
    item: QueueItem,
    clipboard_markers: Vec<ClipboardMarker>,
}
impl Deref for QueuedInput {
    type Target = QueueItem;
    fn deref(&self) -> &QueueItem {
        &self.item
    }
}
tokio::task_local! { static LOCAL_CLIPBOARD_MARKERS: Vec<ClipboardMarker>; }
pub(crate) fn claimed_clipboard_markers() -> Vec<ClipboardMarker> {
    LOCAL_CLIPBOARD_MARKERS
        .try_with(Clone::clone)
        .unwrap_or_default()
}

#[derive(Default)]
struct State {
    pending: VecDeque<QueuedInput>,
    claimed: Option<QueuedInput>,
    busy: bool,
    current_kind: Option<&'static str>,
    stopped: bool,
    worker: Option<JoinHandle<()>>,
}
struct Inner {
    settings: Arc<dyn SettingsPort>,
    diagnostics: Arc<dyn DiagnosticSink>,
    run_turn: RunTurn,
    run_slash: RunSlash,
    is_waiting: IsWaiting,
    hooks: QueueHooks,
    state: Mutex<State>,
    wake: Notify,
}
#[derive(Clone)]
pub struct AgentQueue(Arc<Inner>);
#[derive(Clone)]
pub struct WeakAgentQueue(std::sync::Weak<Inner>);
impl WeakAgentQueue {
    pub fn upgrade(&self) -> Option<AgentQueue> {
        self.0.upgrade().map(AgentQueue)
    }
}

impl AgentQueue {
    pub fn new(
        settings: Arc<dyn SettingsPort>,
        diagnostics: Arc<dyn DiagnosticSink>,
        run_turn: RunTurn,
        run_slash: RunSlash,
        is_waiting: IsWaiting,
        hooks: QueueHooks,
    ) -> Self {
        Self(Arc::new(Inner {
            settings,
            diagnostics,
            run_turn,
            run_slash,
            is_waiting,
            hooks,
            state: Default::default(),
            wake: Notify::new(),
        }))
    }
    pub fn downgrade(&self) -> WeakAgentQueue {
        WeakAgentQueue(Arc::downgrade(&self.0))
    }
    pub fn busy(&self) -> bool {
        self.0.state.lock().busy
    }
    pub fn current_kind(&self) -> Option<&'static str> {
        self.0.state.lock().current_kind
    }
    pub fn pending(&self) -> Vec<QueueItem> {
        self.0
            .state
            .lock()
            .pending
            .iter()
            .map(|pending| pending.item.clone())
            .collect()
    }
    pub fn has_pending(&self) -> bool {
        !self.0.state.lock().pending.is_empty()
    }
    pub fn submit_user(&self, text: impl Into<String>) {
        self.submit_user_with_attachments(text, Vec::new())
    }
    pub fn submit_user_with_attachments(
        &self,
        text: impl Into<String>,
        attachments: Vec<IncomingAttachment>,
    ) {
        self.submit_local_user(text, attachments, Vec::new());
    }
    pub(crate) fn submit_local_user(
        &self,
        text: impl Into<String>,
        attachments: Vec<IncomingAttachment>,
        clipboard_markers: Vec<ClipboardMarker>,
    ) {
        self.push_with_markers(
            QueueItem {
                kind: KIND_USER,
                text: text.into(),
                attachments,
                ..Default::default()
            },
            true,
            clipboard_markers,
        )
    }
    pub fn submit_slash(&self, text: impl Into<String>, urgent: bool, interrupts_wait: bool) {
        self._push(
            QueueItem {
                kind: KIND_SLASH,
                text: text.into(),
                urgent,
                interrupts_wait,
                ..Default::default()
            },
            true,
        )
    }
    pub fn submit_telegram(
        &self,
        text: impl Into<String>,
        message_id: Option<i64>,
        attachments: Vec<IncomingAttachment>,
        resume_wait: bool,
    ) {
        self._push(
            QueueItem {
                kind: KIND_TELEGRAM,
                text: text.into(),
                source_message_id: message_id,
                attachments,
                ..Default::default()
            },
            resume_wait,
        )
    }
    pub fn is_telegram_pending(&self, message_id: i64) -> bool {
        self.0
            .state
            .lock()
            .pending
            .iter()
            .any(|item| item.telegram(message_id))
    }
    pub fn cancel_telegram(&self, message_id: i64) -> bool {
        let mut state = self.0.state.lock();
        let Some(index) = state
            .pending
            .iter()
            .position(|item| item.telegram(message_id))
        else {
            return false;
        };
        state.pending.remove(index);
        drop(state);
        self._notify();
        true
    }
    fn _push(&self, item: QueueItem, resume_wait: bool) {
        self.push_with_markers(item, resume_wait, Vec::new());
    }
    fn push_with_markers(
        &self,
        mut item: QueueItem,
        resume_wait: bool,
        clipboard_markers: Vec<ClipboardMarker>,
    ) {
        let waiting = (self.0.is_waiting)();
        item.submitted_while_waiting =
            waiting && resume_wait && matches!(item.kind, KIND_USER | KIND_TELEGRAM);
        let item = QueuedInput {
            item,
            clipboard_markers,
        };
        let mut state = self.0.state.lock();
        if !state.busy
            && state.pending.is_empty()
            && (item.urgent || item.interrupts_wait || item.submitted_while_waiting || !waiting)
        {
            state.busy = true;
            state.current_kind = Some(item.kind);
            state.claimed = Some(item)
        } else if item.urgent {
            state.pending.push_front(item)
        } else {
            state.pending.push_back(item)
        }
        drop(state);
        self.0.wake.notify_one();
        self._notify();
    }
    fn report(&self, level: &str, event: &str, message: &str, error: &str) {
        self.0.diagnostics.record(
            level,
            event,
            message,
            json!({"error":error}).as_object().unwrap(),
        );
    }
    fn _notify(&self) {
        if let Some(callback) = &self.0.hooks.on_change {
            if let Err(e) = callback() {
                self.report(
                    "debug",
                    "queue.on_change_failed",
                    "Queue change callback failed",
                    &e,
                )
            }
        }
    }
    pub fn pending_message_texts(&self) -> Vec<String> {
        self.0
            .state
            .lock()
            .pending
            .iter()
            .filter(|item| !item.text.starts_with('\0'))
            .map(|item| {
                if item.text.is_empty() {
                    item.attachments
                        .iter()
                        .map(|a| a.name.as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                } else {
                    item.text.clone()
                }
            })
            .collect()
    }
    pub fn pop_next_message_for_edit(&self) -> Option<String> {
        let mut state = self.0.state.lock();
        let index = state
            .pending
            .iter()
            .rposition(|item| item.attachments.is_empty() && !item.text.starts_with('\0'))?;
        let text = state.pending.remove(index)?.item.text;
        if state.pending.is_empty() && state.current_kind.is_none() {
            state.busy = false
        }
        drop(state);
        self._notify();
        Some(text)
    }
    pub fn status_text(&self) -> String {
        let n = self
            .0
            .state
            .lock()
            .pending
            .iter()
            .filter(|item| item.kind == KIND_USER)
            .count();
        if n == 0 {
            return String::new();
        }
        Localization::new(&*self.0.settings)
            .t("queue.waiting", json!({"n":n}).as_object().unwrap())
            .unwrap_or_default()
    }
    async fn _next_batch(&self) -> Option<QueuedInput> {
        loop {
            let wake = self.0.wake.notified();
            let waiting = (self.0.is_waiting)();
            {
                let mut state = self.0.state.lock();
                if state.stopped {
                    return None;
                }
                let next = if let Some(claimed) = state.claimed.take() {
                    Some(claimed)
                } else if !waiting || state.pending.front().is_some_and(|item| item.urgent) {
                    state.pending.pop_front()
                } else {
                    let pos = state
                        .pending
                        .iter()
                        .position(|item| item.interrupts_wait || item.submitted_while_waiting);
                    pos.and_then(|index| state.pending.remove(index))
                };
                state.busy = next.is_some();
                state.current_kind = next.as_ref().map(|item| item.kind);
                if next.is_some() {
                    return next;
                }
            }
            self._notify();
            wake.await;
        }
    }
    async fn execute(&self, queued: QueuedInput) -> Result<(), String> {
        let QueuedInput {
            item,
            clipboard_markers,
        } = queued;
        if item.kind == KIND_SLASH {
            return (self.0.run_slash)(item.text).await;
        }
        let mut run = &self.0.run_turn;
        if item.kind == KIND_TELEGRAM {
            if let (Some(start), Some(id)) =
                (&self.0.hooks.on_telegram_start, item.source_message_id)
            {
                start(id).await?
            }
            if let Some(callback) = &self.0.hooks.run_telegram_turn {
                run = callback
            }
        }
        LOCAL_CLIPBOARD_MARKERS
            .scope(clipboard_markers, run(vec![item.text], item.attachments))
            .await
    }
    pub async fn worker(&self) {
        while let Some(item) = self._next_batch().await {
            self._notify();
            if let Err(error) = self.execute(item).await {
                self.report(
                    "error",
                    "queue.turn_failed",
                    "Agent queue turn failed",
                    &error,
                );
                if let Some(display) = &self.0.hooks.on_error {
                    if let Err(e) = display(&error) {
                        self.report(
                            "error",
                            "queue.error_display_failed",
                            "Could not show queue failure",
                            &e,
                        )
                    }
                }
            }
            {
                let mut state = self.0.state.lock();
                if state.pending.is_empty() {
                    state.busy = false;
                    state.current_kind = None
                }
            }
            self._notify()
        }
    }
    pub fn start(&self) -> AbortHandle {
        let mut state = self.0.state.lock();
        if let Some(task) = state.worker.as_ref().filter(|task| !task.is_finished()) {
            return task.abort_handle();
        }
        let queue = self.clone();
        let task = tokio::spawn(async move { queue.worker().await });
        let handle = task.abort_handle();
        state.worker = Some(task);
        handle
    }
    pub async fn stop(&self) {
        let task = {
            let mut state = self.0.state.lock();
            state.stopped = true;
            state.worker.take()
        };
        self.0.wake.notify_one();
        if let Some(task) = task {
            task.abort();
            let _ = task.await;
        }
    }
}
