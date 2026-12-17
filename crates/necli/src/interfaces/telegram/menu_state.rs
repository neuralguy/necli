use super::{input::InputAction, projection::TelegramProjection};
use crate::{
    application::frontend::runtime::FrontendRuntimeService,
    core::{
        models::{primitives::JsonMap, providers::ModelConfigurationView},
        ports::diagnostics::DiagnosticSink,
    },
};
use chrono::NaiveDate;
use futures::future::BoxFuture;
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    future::Future,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
};
use tokio::{
    sync::{oneshot, Notify},
    task::{AbortHandle, Id},
};

static NEXT_INPUT: AtomicU64 = AtomicU64::new(1);
pub struct PendingInput {
    pub id: u64,
    pub future: Option<oneshot::Sender<Option<InputAction>>>,
    pub thread: i64,
    pub hint_message_id: Option<i64>,
    pub callbacks: IndexMap<String, Option<InputAction>>,
    pub accepts_text: bool,
    pub accepts_text_file: bool,
    pub delete_reply: bool,
}
impl PendingInput {
    pub fn new(future: oneshot::Sender<Option<InputAction>>) -> Self {
        Self {
            id: NEXT_INPUT.fetch_add(1, Ordering::Relaxed),
            future: Some(future),
            thread: 0,
            hint_message_id: None,
            callbacks: IndexMap::new(),
            accepts_text: true,
            accepts_text_file: false,
            delete_reply: false,
        }
    }
    pub fn done(&self) -> bool {
        self.future.as_ref().is_none_or(oneshot::Sender::is_closed)
    }
    pub fn resolve(&mut self, answer: Option<InputAction>) -> bool {
        self.future.take().is_some_and(|f| f.send(answer).is_ok())
    }
}
pub type SettingsAction =
    Arc<dyn Fn(Value) -> BoxFuture<'static, Result<(), String>> + Send + Sync>;
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RouteTarget {
    Router(String),
    Model(String, String),
}
#[derive(Default)]
pub struct MenuData {
    pub runtime: Option<Arc<FrontendRuntimeService>>,
    pub projection: Option<Arc<Mutex<TelegramProjection>>>,
    pub model_filter: String,
    pub model_entries: Vec<(String, ModelConfigurationView)>,
    pub model_generation: String,
    pub model_purpose: String,
    pub stopped_generation: Option<i64>,
    pub session_entries: Vec<JsonMap>,
    pub session_generation: String,
    pub topic_confirmation: Option<(String, String, i64, i64)>,
    pub session_page: usize,
    pub session_title_query: String,
    pub session_date: Option<NaiveDate>,
    pub confirmation: Option<(String, String, String, Value)>,
    pub compression_prompt_id: Option<i64>,
    pub settings_generation: u64,
    pub settings_actions: Arc<IndexMap<String, SettingsAction>>,
    pub settings_running: HashSet<String>,
    pub router_filter: String,
    pub route_pick_for: Option<RouteTarget>,
    pub pending: Option<PendingInput>,
    pub _tasks: HashMap<Id, AbortHandle>,
    pub _closing: bool,
}
#[derive(Clone)]
pub struct TelegramMenuState {
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub data: Arc<Mutex<MenuData>>,
    finished: Arc<Notify>,
}
pub struct MenuTask {
    pub handle: AbortHandle,
    result: oneshot::Receiver<Result<(), String>>,
}
impl MenuTask {
    pub fn id(&self) -> Id {
        self.handle.id()
    }
    pub fn cancel(&self) {
        self.handle.abort()
    }
    pub async fn wait(self) -> Result<(), String> {
        self.result
            .await
            .unwrap_or_else(|_| Err("cancelled".into()))
    }
}
impl TelegramMenuState {
    pub fn new(diagnostics: Arc<dyn DiagnosticSink>) -> Self {
        Self {
            diagnostics,
            data: Default::default(),
            finished: Default::default(),
        }
    }
    pub fn spawn(
        &self,
        coro: impl Future<Output = Result<(), String>> + Send + 'static,
    ) -> Result<MenuTask, String> {
        let mut data = self.data.lock();
        if data._closing {
            return Err("Telegram menu state is closing".into());
        }
        let (sender, result) = oneshot::channel();
        let task = tokio::spawn(super::topics::inherit(coro));
        let handle = task.abort_handle();
        let id = handle.id();
        data._tasks.insert(id, handle.clone());
        let this = self.clone();
        tokio::spawn(async move {
            let outcome = match task.await {
                Err(e) if e.is_cancelled() => None,
                Err(e) => Some(Err(e.to_string())),
                Ok(value) => Some(value),
            };
            this._finish_task(id, outcome.as_ref());
            if let Some(value) = outcome {
                let _ = sender.send(value);
            }
        });
        Ok(MenuTask { handle, result })
    }
    pub async fn close(&self) {
        {
            let mut data = self.data.lock();
            if data._closing {
                return;
            }
            data._closing = true;
            data.settings_generation = data.settings_generation.wrapping_add(1);
            data.settings_actions = Default::default();
            if let Some(pending) = data.pending.as_mut() {
                pending.future.take();
            }
            for task in data._tasks.values() {
                task.abort()
            }
        }
        loop {
            let done = self.finished.notified();
            if self.data.lock()._tasks.is_empty() {
                return;
            }
            done.await
        }
    }
    fn _finish_task(&self, id: Id, outcome: Option<&Result<(), String>>) {
        self.data.lock()._tasks.remove(&id);
        self.finished.notify_waiters();
        if let Some(Err(e)) = outcome {
            self.diagnostics.record(
                "ERROR",
                "telegram_menu_task_failed",
                &format!("Telegram background task failed: {e}"),
                json!({"exception":e}).as_object().unwrap(),
            );
        }
    }
}
