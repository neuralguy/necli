//! Telegram queues and frontend behavior. Network calls go through Frankenstein.
use super::{
    attachments::{download_attachment, message_files, AttachmentBot},
    background_views::BackgroundJobView,
    constants::MESSAGE_LIMIT,
    event_mirror::{self as mirror, tr, Failure},
    input::InputBridge,
    keyboards::{build_inline_keyboard, sessions_button_labels, Rows},
    menu_helpers::InlineMenuBridge,
    permissions::ApprovalBridge,
    projection::TelegramProjection,
    rich_delivery::{with_flood_wait, Draft, FinalAnswer, TelegramError as Error, ToolMessage},
    rich_format::{rich_answer, without_infographics, Answer, RICH_TEXT_LIMIT},
    rich_input::{array, field, quote_context, rich_text},
    session_history::{session_history, task_preview_path, ArchivedTask},
    subagent_views::{SubagentView, Tracker},
    task_preview::{Entry, TelegramTaskPreview},
    topics::TelegramTopics,
    updates::{self, Event},
    view_helpers::{escape_html, fit_head},
};
pub use crate::core::models::telegram::{IncomingAttachment, IncomingMessage};
use crate::{
    application::{
        frontend::{
            dependencies::FrontendServices, runtime::FrontendRuntimeService,
            session_service::FrontendSessionService,
        },
        providers::service::ProviderService,
        sessions::service::SharedSession,
        splitlines,
        telegram_pool::TelegramPoolService,
    },
    core::{
        model_mapper::{truthy, value_text},
        models::{
            agent::ModelSelection,
            events::BackgroundJobEvent,
            planning::Plan,
            tools::{ToolCall, ToolExecutionRecord, ToolResult},
        },
        ports::{
            background::BackgroundProcessControl,
            diagnostics::DiagnosticSink,
            frontend_settings::{PermissionSettings, PinnedSessions},
            settings::SettingsPort,
            telegram_pool::TelegramLease,
        },
    },
    interfaces::shared::{
        direct_input::direct_file, localization::Localization,
        session_export::build_export_markdown,
    },
};
use futures::{
    future::{join_all, BoxFuture},
    FutureExt,
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    ops::Deref,
    path::{Path, PathBuf},
    sync::{Arc, Weak},
    time::Duration,
};
use tokio::{
    sync::{mpsc, oneshot, Mutex as AsyncMutex, Notify, OwnedMutexGuard},
    task::JoinHandle,
    time::{sleep, timeout, Instant},
};
const SEND_INTERVAL: Duration = Duration::from_millis(200);
type ApiResult<T> = Result<T, Error>;
type Response<T> = Result<T, String>;

#[derive(Clone, Debug)]
pub struct Upload {
    pub field: String,
    pub filename: String,
    pub content: Arc<[u8]>,
}
impl Upload {
    pub fn new(field: &str, filename: &str, content: Vec<u8>) -> Self {
        Self {
            field: field.into(),
            filename: filename.into(),
            content: content.into(),
        }
    }
    fn path(field: &str, path: &Path) -> Response<Self> {
        Ok(Self::new(
            field,
            &path.file_name().unwrap_or_default().to_string_lossy(),
            std::fs::read(path).map_err(|e| e.to_string())?,
        ))
    }
}
/// Injectable Bot API boundary; fakes never need a token or a live Telegram account.
pub trait TelegramApi: Send + Sync {
    fn id(&self) -> i64;
    fn call<'a>(
        &'a self,
        method: &'a str,
        body: Value,
        files: Vec<Upload>,
    ) -> BoxFuture<'a, ApiResult<Value>>;
    fn download<'a>(&'a self, path: &'a str) -> BoxFuture<'a, ApiResult<Vec<u8>>>;
    fn set_proxy(&self, proxy: &str) -> Response<()>;
}
impl AttachmentBot for dyn TelegramApi {
    fn get_file<'a>(&'a self, id: &'a str) -> BoxFuture<'a, Response<Option<String>>> {
        Box::pin(async move {
            let file = self.call("getFile", json!({"file_id":id}), vec![]).await?;
            Ok(file["file_path"].as_str().map(str::to_string))
        })
    }
    fn download_file<'a>(
        &'a self,
        path: &'a str,
        destination: &'a Path,
    ) -> BoxFuture<'a, Response<()>> {
        Box::pin(async move {
            let bytes = self.download(path).await?;
            std::fs::write(destination, bytes).map_err(|e| e.to_string())
        })
    }
}
struct AttachmentClient(Arc<dyn TelegramApi>);
impl AttachmentBot for AttachmentClient {
    fn get_file<'a>(&'a self, id: &'a str) -> BoxFuture<'a, Response<Option<String>>> {
        self.0.get_file(id)
    }
    fn download_file<'a>(
        &'a self,
        path: &'a str,
        destination: &'a Path,
    ) -> BoxFuture<'a, Response<()>> {
        self.0.download_file(path, destination)
    }
}
// Keep the public injection point used by embedders and loopback tests.
pub use super::transport::NativeBot;
pub use super::view_helpers::split_html_for_telegram;
pub type BotFactory = Arc<dyn Fn(&str, &str) -> Response<Arc<dyn TelegramApi>> + Send + Sync>;
pub type Callback<T> = Arc<dyn Fn() -> T + Send + Sync>;
pub type AsyncCallback = Callback<BoxFuture<'static, Response<()>>>;
pub type Transcriber =
    Arc<dyn Fn(String, String, Vec<u8>) -> BoxFuture<'static, Response<String>> + Send + Sync>;
pub type RunShell = Arc<dyn Fn(String) -> BoxFuture<'static, Response<ToolResult>> + Send + Sync>;
pub type CommandHandler =
    Arc<dyn Fn(String, Option<Value>) -> BoxFuture<'static, Response<()>> + Send + Sync>;
pub type CallbackHandler =
    Arc<dyn Fn(String, Value) -> BoxFuture<'static, Response<()>> + Send + Sync>;
pub type TextListener =
    Arc<dyn Fn(String, Vec<i64>) -> BoxFuture<'static, Response<bool>> + Send + Sync>;
pub type DocumentHandler = Arc<dyn Fn(Value) -> BoxFuture<'static, Response<bool>> + Send + Sync>;
pub type PhotoHandler = Arc<dyn Fn(PathBuf) -> BoxFuture<'static, Response<bool>> + Send + Sync>;
pub type PendingHandler = Arc<dyn Fn(i64) -> bool + Send + Sync>;

/// Only the dependencies used by transport. Menus retain the complete frontend.
#[derive(Clone)]
pub struct BridgeServices {
    pub settings: Arc<dyn SettingsPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub runtime: Option<Arc<FrontendRuntimeService>>,
    pub sessions: Option<Arc<FrontendSessionService>>,
    pub providers: Option<Arc<ProviderService>>,
    pub permissions: Option<Arc<dyn PermissionSettings>>,
    pub pinned: Option<Arc<dyn PinnedSessions>>,
}
impl BridgeServices {
    pub fn new(settings: Arc<dyn SettingsPort>, diagnostics: Arc<dyn DiagnosticSink>) -> Self {
        Self {
            settings,
            diagnostics,
            runtime: None,
            sessions: None,
            providers: None,
            permissions: None,
            pinned: None,
        }
    }
    pub fn frontend<R, M, L>(services: &FrontendServices<R, M, L>) -> Self {
        Self {
            settings: services.settings.clone(),
            diagnostics: services.diagnostics.clone(),
            runtime: Some(services.runtime.clone()),
            sessions: Some(services.sessions.clone()),
            providers: Some(services.providers.clone()),
            permissions: services.permissions.clone(),
            pinned: services.pinned.clone(),
        }
    }
    pub fn runtime(&self) -> Response<&FrontendRuntimeService> {
        self.runtime
            .as_deref()
            .ok_or_else(|| "Telegram runtime is not composed".into())
    }
    pub fn sessions(&self) -> Response<&FrontendSessionService> {
        self.sessions
            .as_deref()
            .ok_or_else(|| "Telegram session service is not composed".into())
    }
    pub fn session(&self) -> Response<SharedSession> {
        self.runtime()?
            .session()
            .ok_or_else(|| "No active session".into())
    }
}
#[derive(Default)]
pub struct BridgeOptions {
    pub pool: Option<Arc<TelegramPoolService>>,
    pub transcribe_voice: Option<Transcriber>,
    pub run_shell: Option<RunShell>,
    pub projection: Option<Arc<Mutex<TelegramProjection>>>,
    pub processes: Option<Arc<dyn BackgroundProcessControl>>,
    pub bot_factory: Option<BotFactory>,
}
#[derive(Default, Clone)]
pub struct Hooks {
    pub topic_busy: Option<Callback<bool>>,
    pub reset_active_topic: Option<AsyncCallback>,
    pub on_disconnect: Option<AsyncCallback>,
    pub on_connect: Option<AsyncCallback>,
    pub can_switch: Option<Callback<bool>>,
    pub is_message_pending: Option<PendingHandler>,
    pub cancel_pending_message: Option<PendingHandler>,
    pub cancel_active_turn: Option<Callback<()>>,
}
#[derive(Default, Clone)]
struct Handlers {
    commands: IndexMap<String, CommandHandler>,
    callback: Option<CallbackHandler>,
    aliases: IndexMap<String, String>,
    text: Option<TextListener>,
    document: Option<DocumentHandler>,
    photo: Option<PhotoHandler>,
}
#[derive(Clone, Debug)]
pub struct SendOptions {
    pub pace_last_chunk: bool,
    pub split: bool,
    pub thread_id: Option<i64>,
    pub reply_parameters: Value,
    pub prefer_rich: bool,
    pub retry: bool,
}
impl Default for SendOptions {
    fn default() -> Self {
        Self {
            pace_last_chunk: true,
            split: true,
            thread_id: None,
            reply_parameters: Value::Null,
            prefer_rich: true,
            retry: true,
        }
    }
}
/// Only an explicit rejection makes it safe to repeat an edited message.
enum EditReceipt {
    Rich,
    Standard(std::vec::IntoIter<String>),
    Rejected,
    Unconfirmed,
}

#[derive(Default)]
pub struct StreamState {
    pub message_id: Option<i64>,
    pub pending: bool,
    pub text: String,
    pub thread_id: Option<i64>,
    pub kind: String,
    pub closed: bool,
    pub terminal: bool,
}
#[derive(Clone)]
pub enum Outgoing {
    Message(String, Value, Option<i64>),
    Draft(Arc<Mutex<Draft>>),
    Answer(FinalAnswer),
    Tool(ToolMessage),
    Archived(ArchivedTask),
    Stream(Arc<Mutex<StreamState>>, String, String),
    Stop,
}
#[derive(Default, Clone)]
pub struct TaskStatusData {
    pub requests: i64,
    pub tool_count: i64,
    pub input_tokens: i64,
    pub cache_tokens: i64,
    pub output_tokens: i64,
    pub history: Vec<String>,
    pub agent_messages: IndexMap<usize, Vec<String>>,
    pub plan: String,
    pub notice: Option<String>,
    pub failure: Option<String>,
    pub retrying: bool,
}
pub struct IncomingQueue {
    sender: mpsc::Sender<IncomingMessage>,
    receiver: AsyncMutex<mpsc::Receiver<IncomingMessage>>,
}
impl IncomingQueue {
    pub fn new(capacity: usize) -> Self {
        let (sender, receiver) = mpsc::channel(capacity);
        Self {
            sender,
            receiver: AsyncMutex::new(receiver),
        }
    }
    pub fn is_empty(&self) -> bool {
        self.sender.capacity() == self.sender.max_capacity()
    }
    pub fn len(&self) -> usize {
        self.sender.max_capacity() - self.sender.capacity()
    }
    pub async fn put(&self, message: IncomingMessage) -> Response<()> {
        self.sender.send(message).await.map_err(|e| e.to_string())
    }
    pub fn put_nowait(&self, message: IncomingMessage) -> Response<()> {
        self.sender.try_send(message).map_err(|e| e.to_string())
    }
    pub async fn get(&self) -> Option<IncomingMessage> {
        self.receiver.lock().await.recv().await
    }
    pub fn get_nowait(&self) -> Option<IncomingMessage> {
        self.receiver.try_lock().ok()?.try_recv().ok()
    }
}
#[derive(Default)]
pub struct Transport {
    pub bot: Option<Arc<dyn TelegramApi>>,
    pub chat_id: Option<i64>,
    pub running: bool,
    pub stopping: bool,
    pub agent_busy: bool,
    pub turn_generation: i64,
    pub topics: Option<Arc<TelegramTopics>>,
    pub incoming_queue: Option<Arc<IncomingQueue>>,
    pub send_queue: Option<mpsc::UnboundedSender<Outgoing>>,
    pub draft_supported: bool,
    pub rich_supported: bool,
    pub draft: Option<Arc<Mutex<Draft>>>,
    pub draft_thread: Option<i64>,
    pub next_thread: Option<i64>,
    pub incoming_threads: HashMap<i64, i64>,
    pub streams: HashMap<String, Arc<Mutex<StreamState>>>,
    pub silent_buffer: Vec<Outgoing>,
    pub silent_partial: String,
    pub buffered_answer: Option<FinalAnswer>,
    pub pending_approvals: HashMap<String, (oneshot::Sender<bool>, Option<i64>)>,
    pub queue_notices: HashMap<i64, i64>,
    pub media_ids: IndexMap<(PathBuf, u128, u64, bool), String>,
    pub typing_requested: bool,
    pub typing_scopes: IndexMap<u64, Option<i64>>,
    pub typing_retry_at: Option<Instant>,
    text_parts: Vec<Value>,
    pub media_groups: HashMap<String, Vec<Value>>,
    pub task_status_message_id: Option<i64>,
    pub task_previews: IndexMap<i64, Arc<TelegramTaskPreview>>,
    pub task_preview_jobs: HashMap<String, (Arc<TelegramTaskPreview>, usize)>,
    pub task_preview_runs: HashMap<String, (Arc<TelegramTaskPreview>, usize)>,
    pub task_status_text: String,
    pub task_status_model: Option<ModelSelection>,
    pub task_status_session: Option<SharedSession>,
    pub task_preview_paths: Option<(PathBuf, PathBuf)>,
    pub task_status_data: TaskStatusData,
    handlers: Handlers,
    runtime: Option<tokio::runtime::Handle>,
    polling: Option<JoinHandle<()>>,
    sender: Option<JoinHandle<()>>,
    typing: Option<JoinHandle<()>>,
    typing_flight: Arc<AsyncMutex<()>>,
    text_parts_task: Option<(Instant, JoinHandle<()>)>,
    pub task_preview_updates: HashMap<i64, JoinHandle<()>>,
    workers: Vec<JoinHandle<()>>,
}
impl Transport {
    fn fresh() -> Self {
        Self {
            draft_supported: true,
            rich_supported: true,
            ..Default::default()
        }
    }
    fn queue(&self, item: Outgoing) {
        if let Some(queue) = &self.send_queue {
            let _ = queue.send(item);
        }
    }
    fn worker(&mut self, task: JoinHandle<()>) {
        self.workers.retain(|t| !t.is_finished());
        self.workers.push(task)
    }
}
pub struct PoolState {
    pub enabled: bool,
    pub pool_status: String,
    pub lease: Option<Arc<dyn TelegramLease>>,
}
pub struct BridgeInner {
    pub services: BridgeServices,
    pub pool: Option<Arc<TelegramPoolService>>,
    pub projection: Option<Arc<Mutex<TelegramProjection>>>,
    pub processes: Option<Arc<dyn BackgroundProcessControl>>,
    pub transcribe_voice: Option<Transcriber>,
    pub run_shell: Option<RunShell>,
    pub state: Mutex<Transport>,
    pub hooks: Mutex<Hooks>,
    pub pool_state: Mutex<PoolState>,
    pub bot_factory: BotFactory,
    pool_lock: AsyncMutex<()>,
    terminal_start: Mutex<Option<oneshot::Sender<()>>>,
    lock: Arc<AsyncMutex<()>>,
    disconnected: Notify,
}
#[derive(Clone)]
pub struct TelegramBridge(Arc<BridgeInner>);

struct PendingShutdown {
    tasks: Vec<JoinHandle<()>>,
    sender: Option<JoinHandle<()>>,
}

/// Own the reservation from its publication through the last activation hook.
/// Dropping the connecting future must not orphan a bot or free it while its
/// old workers are still running.
struct PendingActivation<'a> {
    bridge: &'a TelegramBridge,
    lease: &'a Arc<dyn TelegramLease>,
    lifecycle: Option<OwnedMutexGuard<()>>,
}
impl PendingActivation<'_> {
    fn commit(mut self) {
        self.lifecycle.take();
    }
    async fn rollback(mut self) -> Response<()> {
        if let Some(guard) = self.lifecycle.take() {
            self.bridge.shutdown(guard).await?;
        }
        Ok(())
    }
}
impl Drop for PendingActivation<'_> {
    fn drop(&mut self) {
        let Some(guard) = self.lifecycle.take() else {
            return;
        };
        let runtime = self.bridge.state.lock().runtime.clone();
        let mut pool = self.bridge.pool_state.lock();
        if !pool
            .lease
            .as_ref()
            .is_some_and(|lease| Arc::ptr_eq(lease, self.lease))
        {
            return;
        }
        pool.pool_status = "tg.pool_stopped".into();
        if let Some(runtime) = runtime {
            // Keep the lifecycle lock until the last worker and hook exit.
            drop(pool);
            drop(self.bridge.shutdown_task(&runtime, guard));
        } else {
            // Setup was cancelled before it published a transport.
            pool.lease.take();
            drop(pool);
            let _ = self.lease.release();
            self.bridge.disconnected.notify_waiters();
        }
    }
}

#[derive(Clone)]
pub struct WeakBridge(Weak<BridgeInner>);
impl WeakBridge {
    pub fn upgrade(&self) -> Option<TelegramBridge> {
        self.0.upgrade().map(TelegramBridge)
    }
}
impl Deref for TelegramBridge {
    type Target = BridgeInner;
    fn deref(&self) -> &BridgeInner {
        &self.0
    }
}
impl TelegramBridge {
    pub fn new(services: BridgeServices, opts: BridgeOptions) -> Self {
        let enabled = truthy(&services.settings.get("telegram_enabled", false.into()));
        let factory = opts.bot_factory.unwrap_or_else(|| {
            Arc::new(|token, proxy| Ok(Arc::new(NativeBot::new(token, proxy)?)))
        });
        Self(Arc::new(BridgeInner {
            services,
            pool: opts.pool,
            projection: opts.projection,
            processes: opts.processes,
            transcribe_voice: opts.transcribe_voice,
            run_shell: opts.run_shell,
            state: Mutex::new(Transport::fresh()),
            hooks: Default::default(),
            pool_state: Mutex::new(PoolState {
                enabled,
                pool_status: "tg.pool_disabled".into(),
                lease: None,
            }),
            bot_factory: factory,
            pool_lock: Default::default(),
            terminal_start: Default::default(),
            lock: Default::default(),
            disconnected: Notify::new(),
        }))
    }
    pub fn downgrade(&self) -> WeakBridge {
        WeakBridge(Arc::downgrade(&self.0))
    }
    pub fn localization(&self) -> Localization<'_> {
        Localization::new(&*self.services.settings)
    }
    pub fn t(&self, key: &str) -> String {
        tr(Some(&self.localization()), key, json!({}))
    }
    pub fn translate(&self, key: &str, args: Value) -> String {
        tr(Some(&self.localization()), key, args)
    }
    pub fn record(&self, level: &str, event: &str, message: &str, values: Value) {
        self.services
            .diagnostics
            .record(level, event, message, values.as_object().unwrap())
    }
    pub fn is_running(&self) -> bool {
        self.state.lock().running
    }
    pub fn agent_busy(&self) -> bool {
        self.state.lock().agent_busy
    }
    pub fn chat_id(&self) -> Option<i64> {
        self.state.lock().chat_id
    }
    pub fn active_bot_id(&self) -> Option<i64> {
        self.pool_state
            .lock()
            .lease
            .as_ref()
            .map(|lease| lease.bot().bot_id)
    }
    pub fn topics(&self) -> Option<Arc<TelegramTopics>> {
        self.state.lock().topics.clone()
    }
    pub fn incoming_queue(&self) -> Option<Arc<IncomingQueue>> {
        self.state.lock().incoming_queue.clone()
    }
    pub fn bot(&self) -> Option<Arc<dyn TelegramApi>> {
        self.state.lock().bot.clone()
    }
    fn _configured_proxy(&self) -> String {
        value_text(&self.services.settings.get("proxy", "".into()))
            .trim()
            .into()
    }
    fn _create_bot(&self, token: &str, proxy: &str) -> Response<Arc<dyn TelegramApi>> {
        (self.bot_factory)(token, proxy)
    }
    fn check_switch(&self) -> Response<()> {
        let can_switch = self.hooks.lock().can_switch.clone();
        if can_switch.is_some_and(|check| !check())
            || self.agent_busy()
            || !self.state.lock().pending_approvals.is_empty()
        {
            return Err(self.t("tg.pool_busy"));
        }
        Ok(())
    }
    /// Reserve exactly one automatic connection before the terminal accepts
    /// input. Manual selection or disable always wins, even before first poll.
    pub fn prepare_terminal_start(&self) -> Option<oneshot::Receiver<()>> {
        if self.is_running() {
            return None;
        }
        {
            let mut state = self.pool_state.lock();
            if !state.enabled {
                return None;
            }
            state.pool_status = "tg.pool_connecting".into();
        }
        let (cancel, cancelled) = oneshot::channel();
        *self.terminal_start.lock() = Some(cancel);
        Some(cancelled)
    }

    fn cancel_terminal_start(&self) {
        if let Some(cancel) = self.terminal_start.lock().take() {
            let _ = cancel.send(());
        }
    }

    pub async fn connect_terminal_start(
        &self,
        mut cancelled: oneshot::Receiver<()>,
    ) -> Response<(bool, String)> {
        let _pool = tokio::select! {
            biased;
            _ = &mut cancelled => return Ok((false, self.t("tg.pool_stopped"))),
            guard = self.pool_lock.lock() => guard,
        };
        tokio::select! {
            biased;
            _ = cancelled => {
                // A manual command may arrive during the second getMe, after
                // the lease has moved from the local future into pool_state.
                self.stop().await?;
                Ok((false, self.t("tg.pool_stopped")))
            }
            result = self.connect_locked(None, true) => {
                match &result {
                    Ok((false, info)) => self.pool_state.lock().pool_status = info.clone(),
                    Err(_) => self.pool_state.lock().pool_status = "tg.pool_stopped".into(),
                    _ => {}
                }
                result
            }
        }
    }

    pub async fn connect_pool(&self, bot_id: Option<i64>) -> Response<(bool, String)> {
        self.cancel_terminal_start();
        let _pool = self.pool_lock.lock().await;
        self.connect_locked(bot_id, false).await
    }

    async fn connect_locked(&self, bot_id: Option<i64>, initial: bool) -> Response<(bool, String)> {
        let pool = self.pool.as_ref().ok_or("Telegram pool is not composed")?;
        {
            // A cancelled activation or stop can still be draining asynchronously.
            let _lifecycle = self.lock.lock().await;
            if self.is_running() && (bot_id.is_none() || bot_id == self.active_bot_id()) {
                return Ok((true, self.pool_state.lock().pool_status.clone()));
            }
        }
        // Initial connection owns an empty bridge; it never replaces a live
        // bot. Opening /help during getMe must not invalidate that handshake.
        if !initial {
            self.check_switch()?;
        }
        for entry in pool.list_bots()? {
            if bot_id.is_some_and(|id| entry.bot.bot_id != id) || entry.bot.chat_id.is_none() {
                continue;
            }
            let Some(lease) = pool.acquire(entry.bot.bot_id)? else {
                continue;
            };
            let mut adopted = false;
            let result: Response<(bool, String)> = async {
                let identity = lease.bot();
                let candidate = self._create_bot(&identity.token, &self._configured_proxy())?;
                let me = candidate.call("getMe", json!({}), vec![]).await?;
                drop(candidate);
                if me["id"] != identity.bot_id {
                    return Err("Bot identity does not match its token".into());
                }
                if !initial {
                    self.check_switch()?;
                }
                self.stop().await?;
                let activation = PendingActivation {
                    bridge: self,
                    lease: &lease,
                    lifecycle: Some(self.lock.clone().lock_owned().await),
                };
                self.pool_state.lock().lease = Some(lease.clone());
                adopted = true;
                let (started, info) = self
                    .start_locked(&identity.token, identity.chat_id.ok_or("Missing chat ID")?)
                    .await?;
                if !started {
                    activation.rollback().await?;
                    self.pool_state.lock().pool_status = info.clone();
                    return Ok((false, info));
                }
                let on_connect = self.hooks.lock().on_connect.clone();
                if let Some(callback) = on_connect {
                    callback().await?
                }
                lease.set_state("running")?;
                self.pool_state.lock().pool_status = info.clone();
                activation.commit();
                Ok((true, info))
            }
            .await;
            if result.is_err() {
                if adopted {
                    self.stop().await?
                }
                if !self.is_running() {
                    self.pool_state.lock().pool_status = "tg.pool_stopped".into()
                }
            }
            if !adopted {
                lease.release()?
            }
            return result;
        }
        Ok((false, self.t("tg.pool_no_free")))
    }
    pub async fn set_enabled(&self, enabled: bool) -> Response<(bool, String)> {
        self.cancel_terminal_start();
        self.pool_state.lock().enabled = enabled;
        self.services
            .settings
            .set_value("telegram_enabled", enabled.into())?;
        if enabled {
            let (started, info) = self.connect_pool(None).await?;
            if !started {
                self.pool_state.lock().pool_status = info.clone()
            }
            return Ok((started, info));
        }
        let _pool = self.pool_lock.lock().await;
        self.stop().await?;
        self.pool_state.lock().pool_status = "tg.pool_disabled".into();
        Ok((true, self.t("tg.pool_disabled")))
    }
}
impl TelegramBridge {
    pub async fn start(&self, token: &str, chat_id: i64) -> Response<(bool, String)> {
        let _lock = self.lock.lock().await;
        self.start_locked(token, chat_id).await
    }
    async fn start_locked(&self, token: &str, chat_id: i64) -> Response<(bool, String)> {
        if self.pool.is_some()
            && self.pool_state.lock().lease.as_ref().is_none_or(|l| {
                let b = l.bot();
                b.token != token || b.chat_id != Some(chat_id)
            })
        {
            return Err("Bot transport requires an exclusive pool reservation".into());
        }
        if self.is_running() {
            return Ok((true, "already running".into()));
        }
        let proxy = self._configured_proxy();
        let setup: Response<_> = async {
            let bot = self._create_bot(token, &proxy)?;
            let me = bot.call("getMe", json!({}), vec![]).await?;
            if self.active_bot_id().is_some_and(|id| me["id"] != id) {
                return Err("Bot identity does not match its reservation".into());
            }
            let username = field(&me, "username").to_string();
            let topics = if self.hooks.lock().topic_busy.is_some()
                && chat_id > 0
                && me["has_topics_enabled"] == true
            {
                self.pool
                    .as_ref()
                    .map(|pool| {
                        TelegramTopics::new(
                            pool,
                            bot.clone(),
                            username.clone(),
                            chat_id,
                            self.services.clone(),
                        )
                        .map(Arc::new)
                    })
                    .transpose()?
            } else {
                None
            };
            bot.call(
                "deleteWebhook",
                json!({"drop_pending_updates":true}),
                vec![],
            )
            .await?;
            self.record(
                "info",
                "telegram.bot.connected",
                "Telegram bot connected",
                json!({"username":username,"bot_id":me["id"]}),
            );
            Ok((bot, topics, username))
        }
        .await;
        let (bot, topics, username) = match setup {
            Ok(setup) => setup,
            Err(error) => {
                self.record(
                    "warning",
                    "telegram.bot.init_failed",
                    &format!("Telegram bot initialization failed: {error}"),
                    json!({"exception":error}),
                );
                return Ok((false, format!("connection error: {error}")));
            }
        };
        let (tx, rx) = mpsc::unbounded_channel();
        let mut d = self.state.lock();
        d.bot = Some(bot);
        d.chat_id = Some(chat_id);
        d.topics = topics;
        d.send_queue = Some(tx);
        d.incoming_queue = Some(Arc::new(IncomingQueue::new(1000)));
        d.running = true;
        d.runtime = Some(tokio::runtime::Handle::current());
        let this = self.clone();
        d.polling = Some(tokio::spawn(
            async move { this._supervise_polling(proxy).await },
        ));
        let this = self.clone();
        d.sender = Some(tokio::spawn(async move { this._run_sender(rx).await }));
        Ok((true, format!("@{username}")))
    }
    pub async fn wait_for_disconnect(&self) {
        let disconnect = self.disconnected.notified();
        let connected = {
            let state = self.state.lock();
            state.running || state.stopping
        };
        if connected {
            disconnect.await
        }
    }
    async fn _watch_proxy(&self, bot: Arc<dyn TelegramApi>, mut proxy: String) {
        loop {
            sleep(Duration::from_secs(1)).await;
            let configured = self._configured_proxy();
            if configured == proxy {
                continue;
            }
            proxy = configured;
            if bot.set_proxy(&proxy).is_err() {
                self.record(
                    "warning",
                    "telegram.proxy.invalid",
                    "Telegram proxy is invalid. The existing connection was kept",
                    json!({}),
                );
                continue;
            }
            self.record(
                "info",
                "telegram.proxy.changed",
                "Telegram connection switched to the configured proxy route",
                json!({}),
            );
        }
    }
    async fn _supervise_polling(&self, proxy: String) {
        let result = std::panic::AssertUnwindSafe(self._run_polling(proxy))
            .catch_unwind()
            .await;
        let _lock = self.lock.lock().await;
        {
            let mut state = self.state.lock();
            if state.stopping {
                return;
            }
            // Shutdown must not abort or join the polling task itself.
            // Hold the lifecycle lock so no new connection can replace it.
            state.polling.take();
        }
        if result.is_err() {
            self.record(
                "warning",
                "telegram.polling.crashed",
                "Telegram polling worker crashed",
                json!({}),
            );
        }
        if let Some(shutdown) = self.begin_shutdown() {
            let _ = self.finish_shutdown(shutdown).await;
        }
        self.pool_state.lock().pool_status = "tg.pool_stopped".into();
    }
    async fn _run_polling(&self, proxy: String) {
        let Some(bot) = self.bot() else { return };
        if self.state.lock().stopping {
            return;
        }
        let this = self.clone();
        let monitored = bot.clone();
        let watcher = tokio::spawn(async move { this._watch_proxy(monitored, proxy).await });
        self.state.lock().worker(watcher);
        let mut offset = None::<i64>;
        let mut delay = 1.;
        while self.is_running() && !self.state.lock().stopping {
            match updates::poll(bot.as_ref(), &mut offset).await {
                Ok(updates) => {
                    delay = 1.;
                    for update in updates {
                        let this = self.clone();
                        let task = tokio::spawn(async move {
                            if let Err(error) = this.handle_update(update).await {
                                this.record(
                                    "warning",
                                    "telegram.update.failed",
                                    "Telegram update failed",
                                    json!({"exception":error}),
                                )
                            }
                        });
                        self.state.lock().worker(task)
                    }
                    tokio::task::yield_now().await;
                }
                Err(Error::RetryAfter { retry_after, .. }) => {
                    sleep(retry_after.max(Duration::from_secs(1))).await
                }
                // A transient authorization failure after a successful
                // getMe does not end polling. Keep the lease
                // and the offset while retrying, without exposing errors
                // supplied by the remote server in the diagnostic log.
                Err(error) => {
                    if delay == 1. && matches!(error, Error::Unauthorized(_)) {
                        self.record(
                            "warning",
                            "telegram.polling.retry",
                            "Telegram polling authorization failed; retrying",
                            json!({}),
                        );
                    }
                    sleep(Duration::from_secs_f64(delay)).await;
                    delay = (delay * 1.3).min(5.)
                }
            }
        }
    }
    async fn _run_sender(&self, mut rx: mpsc::UnboundedReceiver<Outgoing>) {
        while let Some(item) = rx.recv().await {
            if !self.is_running() || self.bot().is_none() {
                break;
            }
            let outcome = match item {
                Outgoing::Stop => break,
                Outgoing::Message(text, markup, thread_id) => self
                    ._bot_send(
                        &text,
                        markup,
                        SendOptions {
                            thread_id,
                            ..Default::default()
                        },
                    )
                    .await
                    .map(|_| ())
                    .map_err(String::from),
                Outgoing::Draft(draft) => self._deliver_draft(draft).await,
                Outgoing::Answer(answer) => self._send_final(answer).await,
                Outgoing::Tool(tool) => self._send_tool_message(tool).await,
                Outgoing::Archived(task) => self._send_archived_task(task).await,
                Outgoing::Stream(state, text, kind) => {
                    self._deliver_stream(state, text, kind).await
                }
            };
            if let Err(error) = outcome {
                self.record(
                    "warning",
                    "telegram.send.item_failed",
                    "Telegram queued item could not be delivered",
                    json!({"exception":error}),
                )
            }
        }
    }
    pub async fn stop(&self) -> Response<()> {
        let guard = self.lock.clone().lock_owned().await;
        self.shutdown(guard).await
    }
    async fn shutdown(&self, guard: OwnedMutexGuard<()>) -> Response<()> {
        let Some(task) = self.shutdown_task(&tokio::runtime::Handle::current(), guard) else {
            return Ok(());
        };
        task.await
            .map_err(|_| "Telegram shutdown task failed".to_owned())?
    }
    // A caller can cancel its wait, but not a half-complete shutdown. The task
    // owns the lock so no subsequent connection can reuse this one's state.
    fn shutdown_task(
        &self,
        runtime: &tokio::runtime::Handle,
        guard: OwnedMutexGuard<()>,
    ) -> Option<JoinHandle<Response<()>>> {
        let shutdown = self.begin_shutdown()?;
        let bridge = self.clone();
        Some(runtime.spawn(async move {
            let _guard = guard;
            bridge.finish_shutdown(shutdown).await
        }))
    }
    // Stop input and preview writers before yielding to the drain task. A
    // scheduled edit must not race a disconnect or a subsequent connection.
    fn begin_shutdown(&self) -> Option<PendingShutdown> {
        let mut d = self.state.lock();
        if !d.running && d.bot.is_none() && self.pool_state.lock().lease.is_none() {
            return None;
        }
        d.stopping = true;
        let mut tasks = vec![];
        tasks.extend(d.polling.take());
        tasks.extend(d.typing.take());
        tasks.extend(d.task_preview_updates.drain().map(|(_, task)| task));
        for task in &tasks {
            task.abort();
        }
        if d.bot.is_some()
            && d.sender
                .as_ref()
                .is_some_and(|sender| !sender.is_finished())
        {
            d.running = true;
            d.queue(Outgoing::Stop);
        }
        Some(PendingShutdown {
            tasks,
            sender: d.sender.take(),
        })
    }
    async fn finish_shutdown(&self, pending: PendingShutdown) -> Response<()> {
        let PendingShutdown { mut tasks, sender } = pending;
        if let Some(mut sender) = sender {
            match timeout(Duration::from_secs(5), &mut sender).await {
                Ok(Ok(())) => {}
                outcome => {
                    self.record(
                        "warning",
                        "telegram.send_queue.drain_failed",
                        "Telegram queued output could not be fully delivered during shutdown",
                        json!({"exception":format!("{outcome:?}")}),
                    );
                    sender.abort();
                    let _ = sender.await;
                }
            }
        }
        let discarded = {
            let mut d = self.state.lock();
            d.running = false;
            if let Some((_, task)) = d.text_parts_task.take() {
                tasks.push(task);
                d.text_parts.clear();
            }
            tasks.extend(d.task_preview_updates.drain().map(|(_, task)| task));
            tasks.append(&mut d.workers);
            d.silent_buffer.len() + usize::from(d.buffered_answer.is_some())
        };
        if discarded > 0 {
            self.record(
                "warning",
                "telegram.silent_buffer.discarded",
                "Telegram silent output discarded during shutdown",
                json!({"count":discarded}),
            )
        }
        for task in &tasks {
            task.abort()
        }
        for outcome in join_all(tasks).await {
            if let Err(error) = outcome {
                if !error.is_cancelled() {
                    self.record(
                        "debug",
                        "telegram.task.stop_failed",
                        "Telegram task stop failed",
                        json!({"exception":error.to_string()}),
                    )
                }
            }
        }
        self.discard_draft();
        {
            let mut d = self.state.lock();
            let generation = d.turn_generation;
            *d = Transport::fresh();
            d.turn_generation = generation;
            // New disconnect observers must still wait for reset and lease release.
            d.stopping = true;
        }
        let on_disconnect = self.hooks.lock().on_disconnect.clone();
        let result = if let Some(callback) = on_disconnect {
            std::panic::AssertUnwindSafe(async { callback().await })
                .catch_unwind()
                .await
                .unwrap_or_else(|_| Err("Telegram disconnect handler panicked".into()))
        } else {
            Ok(())
        };
        let released = self
            .pool_state
            .lock()
            .lease
            .take()
            .map(|lease| lease.release())
            .transpose();
        self.state.lock().stopping = false;
        self.disconnected.notify_waiters();
        released?;
        result?;
        self.record(
            "info",
            "telegram.bridge.stopped",
            "Telegram bridge stopped",
            json!({}),
        );
        Ok(())
    }
    pub async fn recent_updates(&self, token: &str) -> Response<Vec<Value>> {
        let bot = self._create_bot(token, &self._configured_proxy())?;
        let value = timeout(
            Duration::from_secs(10),
            bot.call("getUpdates", json!({}), vec![]),
        )
        .await
        .map_err(|e| e.to_string())??;
        Ok(array(&value).to_vec())
    }
    pub async fn test_send(&self, token: &str, chat_id: i64, text: &str) -> (bool, String) {
        let result: Response<_> = async {
            let bot = self._create_bot(token, &self._configured_proxy())?;
            Ok(bot
                .call(
                    "sendRichMessage",
                    json!({"chat_id":chat_id,"rich_message":self._rich_task_card(text,&[])}),
                    vec![],
                )
                .await?)
        }
        .await;
        match result {
            Ok(_) => (true, "ok".into()),
            Err(error) => (false, error),
        }
    }
}
fn user(message: &Value) -> &Value {
    message.get("from").unwrap_or(&message["from_user"])
}
fn id(message: &Value) -> i64 {
    message["message_id"].as_i64().unwrap_or_default()
}
fn thread(message: &Value) -> Option<i64> {
    message["message_thread_id"].as_i64()
}
fn slash(cmd: &str) -> String {
    if cmd.starts_with('/') {
        cmd.into()
    } else {
        format!("/{cmd}")
    }
}
impl TelegramBridge {
    /// Apply the authorized chat filter before invoking any callback or reading files.
    pub async fn handle_update(&self, update: Value) -> Response<()> {
        if !self.is_running() {
            return Ok(());
        }
        let Some(chat_id) = self.chat_id() else {
            return Ok(());
        };
        let Some(event) = Event::authorized(update, chat_id) else {
            return Ok(());
        };
        let destination = thread(event.message()).unwrap_or_default();
        let process = async {
            match event {
                Event::Message(message) => self._on_msg(message).await,
                Event::Callback(callback) => self._on_cb(&callback).await,
                Event::Stopped(stop) => self._stop_draft(&stop).await,
            }
        };
        if let Some(topics) = self.topics() {
            topics.scope(destination, process).await
        } else {
            process.await
        }
    }
    async fn _on_msg(&self, message: Value) -> Response<()> {
        if let (Some(topics), Some(thread)) = (self.topics(), thread(&message)) {
            if let Some(created) = message.get("forum_topic_created").filter(|v| !v.is_null()) {
                let _lock = topics.lock.lock().await;
                topics.prepare(thread, "", created["is_name_implicit"] == true, false)?;
                return Ok(());
            }
            if !field(&message["forum_topic_edited"], "name").is_empty() {
                let _lock = topics.lock.lock().await;
                if let Some((id, true)) = topics.bindings()?.get(&thread) {
                    topics.bind(thread, Some(id), false)?
                }
                return Ok(());
            }
        }
        let raw = field(&message, "text");
        let mut text = if raw.is_empty() {
            field(&message, "caption")
        } else {
            raw
        }
        .trim()
        .to_string();
        if !message["rich_message"].is_null() {
            text = rich_text(&message["rich_message"])
        }
        if !message["quote"].is_null() {
            let quote = quote_context(&message["quote"]);
            if !quote.is_empty() {
                text = format!("{text}\n\n{quote}").trim().into()
            }
        }
        let label = text.to_lowercase();
        let plain = message["text"].is_string()
            && message["quote"].is_null()
            && message["forward_origin"].is_null()
            && message["via_bot"].is_null()
            && !text.is_empty()
            && !text.starts_with('/')
            && !self.state.lock().handlers.aliases.contains_key(&label)
            && !sessions_button_labels().contains(&label);
        let shell = self.run_shell.is_some() && text.starts_with('!');
        let buffer = plain && (!shell || raw.chars().count() >= MESSAGE_LIMIT / 2);
        let mut previous = Vec::new();
        let immediate = {
            let mut d = self.state.lock();
            let now = Instant::now();
            if let Some((deadline, task)) = d.text_parts_task.take() {
                task.abort();
                let first = &d.text_parts[0];
                if !buffer
                    || shell
                    || now > deadline
                    || user(&message)["id"] != user(first)["id"]
                    || thread(&message) != thread(first)
                {
                    previous = std::mem::take(&mut d.text_parts);
                }
            }
            if buffer {
                d.text_parts.push(message);
                self.arm_parts(&mut d, now + Duration::from_millis(500));
                None
            } else {
                Some(message)
            }
        };
        self.flush_text_parts(previous).await?;
        if let Some(message) = immediate {
            self.accept_message(message, text, vec![]).await?;
        }
        Ok(())
    }
    fn arm_parts(&self, d: &mut Transport, deadline: Instant) {
        let this = self.clone();
        let task = tokio::spawn(super::topics::inherit(async move {
            tokio::time::sleep_until(deadline).await;
            let parts = {
                let mut d = this.state.lock();
                if d.text_parts_task
                    .as_ref()
                    .is_none_or(|(_, task)| task.id() != tokio::task::id())
                {
                    return;
                }
                d.text_parts_task = None;
                std::mem::take(&mut d.text_parts)
            };
            if let Err(e) = this.flush_text_parts(parts).await {
                this.record(
                    "warning",
                    "telegram.input.failed",
                    "Telegram input failed",
                    json!({"exception":e}),
                )
            }
        }));
        d.text_parts_task = Some((deadline, task));
    }
    async fn flush_text_parts(&self, mut parts: Vec<Value>) -> Response<()> {
        parts.sort_by_key(id);
        let mut parts = parts.into_iter();
        let Some(first) = parts.next() else {
            return Ok(());
        };
        let mut text = field(&first, "text").trim_start().to_owned();
        let mut continuations = Vec::new();
        for part in parts {
            text.push('\n');
            text.push_str(field(&part, "text"));
            continuations.push(id(&part));
        }
        text.truncate(text.trim_end().len());
        self.accept_message(first, text, continuations).await
    }
    async fn accept_message(
        &self,
        mut message: Value,
        mut text: String,
        continuations: Vec<i64>,
    ) -> Response<()> {
        if let Some(topics) = self.topics() {
            topics.set_thread(thread(&message).unwrap_or_default())
        }
        let mut attachments = vec![];
        let group = message["media_group_id"].as_str().map(str::to_string);
        let handlers = self.state.lock().handlers.clone();
        if let Some(handler) = handlers.document.filter(|_| {
            group.is_none() && !message["document"].is_null() && message["animation"].is_null()
        }) {
            if handler(message["document"].clone()).await? {
                return Ok(());
            }
        }
        let mut files = message_files(&message);
        if let Some(group) = group.as_ref().filter(|_| !files.is_empty()) {
            {
                let mut d = self.state.lock();
                if let Some(messages) = d.media_groups.get_mut(group) {
                    messages.push(message);
                    return Ok(());
                }
                d.media_groups.insert(group.clone(), vec![message]);
            }
            sleep(Duration::from_millis(400)).await;
            let mut messages = self
                .state
                .lock()
                .media_groups
                .remove(group)
                .ok_or("media group unavailable")?;
            messages.sort_by_key(id);
            message = messages[0].clone();
            text = messages
                .iter()
                .map(|m| field(m, "caption").trim())
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join("\n");
            files = messages.iter().flat_map(message_files).collect();
        }
        if !files.is_empty() {
            let result: Response<bool> = async {
                let sessions = self.services.sessions()?;
                let preview = if text.is_empty() {
                    files[0]
                        .2
                        .as_deref()
                        .filter(|s| !s.is_empty())
                        .unwrap_or(&files[0].0)
                } else {
                    &text
                };
                let session = if let Some(topics) = self.topics() {
                    let _lock = topics.lock.lock().await;
                    topics.prepare(topics.thread(), preview, false, true)?
                } else {
                    let session = self.services.session()?;
                    if session.lock().message_count() == 0 {
                        sessions.rename(&mut session.lock(), preview)?
                    }
                    session
                };
                let directory = sessions
                    .location(&session.lock(), true)?
                    .join("attachments");
                let bot = AttachmentClient(self.bot().ok_or("Telegram bot unavailable")?);
                let notice = self.attachment_download_notice().await;
                let results = join_all(files.iter().map(|(kind, file_id, name)| {
                    download_attachment(&bot, &directory, kind, file_id, name.as_deref())
                }))
                .await;
                if let Some(id) = notice {
                    self.delete_message(id).await
                }
                attachments = results.into_iter().collect::<Response<Vec<_>>>()?;
                if let Some(photo) = handlers
                    .photo
                    .filter(|_| group.is_none() && truthy(&message["photo"]))
                {
                    if photo(attachments[0].path.clone()).await? {
                        self.delete_message(id(&message)).await;
                        return Ok(true);
                    }
                }
                Ok(false)
            }
            .await;
            match result {
                Ok(true) => return Ok(()),
                Ok(false) => {}
                Err(error) => {
                    self.record(
                        "warning",
                        "telegram.attachment.intake_failed",
                        "Не удалось принять вложение из Telegram",
                        json!({"exception":error}),
                    );
                    self.say(&escape_html(self.t("tgm.attachment_download_failed")))
                        .await;
                    return Ok(());
                }
            }
        }
        if !message["voice"].is_null() {
            let transcript = self._voice_text(&message, &message["voice"]).await;
            if transcript.is_empty() {
                return Ok(());
            }
            if !text.is_empty() {
                text.push_str("\n\n")
            }
            text.push_str(&transcript);
            if text.starts_with('/') {
                text = format!("{}: {text}", self.t("tgm.voice_transcript"))
            }
        }
        if text.is_empty() && attachments.is_empty() {
            return Ok(());
        }
        let controls = attachments.is_empty()
            && [
                "voice",
                "rich_message",
                "forward_origin",
                "via_bot",
                "quote",
            ]
            .iter()
            .all(|key| message[*key].is_null());
        if controls {
            if let Some(alias) = handlers.aliases.get(&text.to_lowercase()) {
                if self.topics().is_some() {
                    self.remove_reply_keyboard().await;
                    return Ok(());
                }
                text = alias.clone()
            }
            if let Some(listener) = handlers.text {
                let mut ids = vec![id(&message)];
                ids.extend(&continuations);
                match listener(text.clone(), ids).await {
                    Ok(true) => return Ok(()),
                    Ok(false) => {}
                    Err(error) => self.record(
                        "error",
                        "telegram.text_listener.failed",
                        "Telegram text listener failed",
                        json!({"exception":error}),
                    ),
                }
            }
            if let Some(shell) = self.run_shell.clone().filter(|_| {
                text.starts_with('!')
                    && message["text"].is_string()
                    && !user(&message).is_null()
                    && user(&message)["is_bot"] != true
            }) {
                let command = field(&message, "text")
                    .trim_start()
                    .chars()
                    .skip(1)
                    .collect::<String>();
                if self.state.lock().stopping || command.trim().is_empty() {
                    return Ok(());
                }
                if message["chat"]["type"] != "private" {
                    self.say(&escape_html(self.t("tgm.shell_private_only")))
                        .await;
                } else if !continuations.is_empty() {
                    self.say(&escape_html(self.t("tgm.shell_single_message")))
                        .await;
                } else {
                    let this = self.clone();
                    let task = tokio::spawn(super::topics::inherit(async move {
                        this._reply_to_direct_input(&command, shell).await
                    }));
                    self.state.lock().worker(task);
                }
                return Ok(());
            }
            if text.starts_with('/') {
                let (command, argument) = text
                    .split_once(char::is_whitespace)
                    .map_or((text.as_str(), ""), |(c, a)| (c, a.trim_start()));
                let command = command.split('@').next().unwrap().to_lowercase();
                if self
                    ._dispatch_command(&command, argument, Some(message.clone()))
                    .await
                {
                    return Ok(());
                }
            }
        }
        if let Some(thread) = thread(&message) {
            self.state
                .lock()
                .incoming_threads
                .insert(id(&message), thread);
        }
        let sender = user(&message);
        let input = IncomingMessage {
            text: text.clone(),
            chat_id: message["chat"]["id"].as_i64().unwrap_or_default(),
            user_id: sender["id"].as_i64().unwrap_or_default(),
            username: field(sender, "username").into(),
            message_id: Some(id(&message)),
            attachments,
        };
        self.incoming_queue()
            .ok_or("Telegram input queue unavailable")?
            .put(input)
            .await?;
        self.record(
            "info",
            "telegram.input.received",
            "Telegram input received",
            json!({"text":text.chars().take(80).collect::<String>()}),
        );
        Ok(())
    }
    async fn _on_cb(&self, cb: &Value) -> Response<()> {
        let data = field(cb, "data");
        let handlers = self.state.lock().handlers.clone();
        if let Some(topics) = self.topics() {
            if cb["message"]["date"] == 0 || !cb["message"].is_object() {
                self.answer_callback(cb, &self.t("tgm.stale_menu"), true)
                    .await;
                return Ok(());
            }
            topics.set_thread(thread(&cb["message"]).unwrap_or_default());
            if let Some(command) = data.strip_prefix("cmd:") {
                if !handlers.commands.contains_key(command) {
                    self.answer_callback(cb, &self.t("tgm.stale_menu"), true)
                        .await;
                    return Ok(());
                }
                self.answer_callback(cb, "", false).await;
                if let Some(listener) = handlers.text {
                    listener(command.into(), vec![]).await?;
                }
                self._dispatch_command(command, "", None).await;
                return Ok(());
            }
            if [
                "compress:",
                "stop:",
                "status:",
                "approve:",
                "deny:",
                "poll:",
            ]
            .iter()
            .any(|prefix| data.starts_with(prefix))
                && !self.in_active_topic(None)?
            {
                self.answer_callback(cb, &self.t("tgm.topic_inactive"), true)
                    .await;
                return Ok(());
            }
        }
        if data.starts_with("queue:cancel:") {
            return self.cancel_queued_message(cb).await;
        }
        if data.starts_with("approve:") || data.starts_with("deny:") {
            self._resolve_approval(data, cb).await;
            return Ok(());
        }
        if let Some(handler) = handlers.callback {
            if let Err(error) = handler(data.into(), cb.clone()).await {
                self.record(
                    "warning",
                    "telegram.callback.failed",
                    &format!("Telegram callback {data} failed: {error}"),
                    json!({"callback":data,"exception":error}),
                );
                self.answer_callback(cb, &self.t("common.error"), true)
                    .await
            }
        } else {
            self.answer_callback(cb, "", false).await
        }
        Ok(())
    }
    async fn _dispatch_command(
        &self,
        command: &str,
        argument: &str,
        message: Option<Value>,
    ) -> bool {
        let Some(handler) = self.state.lock().handlers.commands.get(command).cloned() else {
            return false;
        };
        let result: Response<()> = async {
            if self.topics().is_some()
                && matches!(command, "/stop" | "/status" | "/plan" | "/compress")
                && !self.in_active_topic(None)?
            {
                self.say(&self.t("tgm.topic_inactive")).await;
            } else {
                handler(argument.into(), message).await?
            }
            Ok(())
        }
        .await;
        if let Err(error) = result {
            self.record(
                "warning",
                "telegram.command.failed",
                &format!("Telegram command {command} failed: {error}"),
                json!({"command":command,"exception":error}),
            );
            self.say(&format!(
                "❌ <i>cmd {}: {}</i>",
                escape_html(command),
                escape_html(error)
            ))
            .await;
        }
        true
    }
    pub fn register_command(&self, cmd: &str, handler: CommandHandler) {
        self.state
            .lock()
            .handlers
            .commands
            .insert(slash(cmd).to_lowercase(), handler);
    }
    pub fn register_button_aliases(&self, aliases: &IndexMap<String, String>) {
        let mut d = self.state.lock();
        for (label, cmd) in aliases {
            d.handlers.aliases.insert(label.to_lowercase(), slash(cmd));
        }
    }
    pub fn register_callback_handler(&self, handler: CallbackHandler) {
        self.state.lock().handlers.callback = Some(handler)
    }
    pub fn register_text_listener(&self, handler: TextListener) {
        self.state.lock().handlers.text = Some(handler)
    }
    pub fn register_document_handler(&self, handler: DocumentHandler) {
        self.state.lock().handlers.document = Some(handler)
    }
    pub fn register_photo_handler(&self, handler: PhotoHandler) {
        self.state.lock().handlers.photo = Some(handler)
    }
    pub fn commands(&self) -> Vec<String> {
        self.state
            .lock()
            .handlers
            .commands
            .keys()
            .cloned()
            .collect()
    }
    pub async fn delete_message(&self, message_id: i64) {
        if let (Some(bot), Some(chat)) = (self.bot(), self.chat_id()) {
            if bot
                .call(
                    "deleteMessage",
                    json!({"chat_id":chat,"message_id":message_id}),
                    vec![],
                )
                .await
                .is_err()
            {
                self.record(
                    "warning",
                    "telegram.input.delete_failed",
                    "Could not delete the Telegram message",
                    json!({"error_type":"TelegramAPIError"}),
                );
            }
        }
    }
    pub async fn set_bot_commands(&self, commands: &[(String, String)]) {
        let Some(bot) = self.bot().filter(|_| self.is_running()) else {
            return;
        };
        let commands=commands.iter().map(|(command,description)|json!({"command":command.trim_start_matches('/'),"description":description})).collect::<Vec<_>>();
        if let Err(error) = bot
            .call("setMyCommands", json!({"commands":commands}), vec![])
            .await
        {
            self.record(
                "debug",
                "telegram.bot_commands.update_failed",
                &format!("Telegram command menu update failed: {error}"),
                json!({"exception":error.to_string()}),
            )
        }
    }
    pub fn set_bot_commands_sync(&self, commands: Vec<(String, String)>) {
        let mut d = self.state.lock();
        if let Some(handle) = d.runtime.clone().filter(|_| d.running) {
            let this = self.clone();
            d.worker(handle.spawn(async move { this.set_bot_commands(&commands).await }))
        }
    }
    pub fn in_active_topic(&self, message_id: Option<i64>) -> Response<bool> {
        let Some(topics) = self.topics() else {
            return Ok(true);
        };
        let thread = message_id.map_or_else(
            || topics.thread(),
            |id| {
                self.state
                    .lock()
                    .incoming_threads
                    .get(&id)
                    .copied()
                    .unwrap_or_default()
            },
        );
        let id = self.services.session()?.lock().id.clone();
        Ok(topics.find(&id)? == Some(thread))
    }
    pub fn reply_thread(&self) -> Option<i64> {
        let d = self.state.lock();
        if let Some(topics) = &d.topics {
            Some(topics.thread()).filter(|thread| *thread != 0)
        } else {
            d.draft_thread
        }
    }
    pub async fn begin_queued_message(&self, message_id: i64) {
        {
            let mut d = self.state.lock();
            d.next_thread = d.incoming_threads.remove(&message_id);
            if let Some(topics) = &d.topics {
                topics.set_thread(d.next_thread.unwrap_or_default())
            }
        }
        self.clear_queued_message(message_id).await
    }
}
fn escaped_attribute(text: &str) -> String {
    escape_html(text)
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}
fn unconfirmed(e: &Error) -> bool {
    matches!(e, Error::Network(_) | Error::Server(_))
}
fn unchanged(e: &Error) -> bool {
    e.description().to_lowercase().contains("not modified")
}
impl TelegramBridge {
    pub fn rich_messages(&self) -> bool {
        self.state.lock().rich_supported
    }
    pub fn _rich_task_card(&self, text: &str, rows: &[Vec<(String, String)>]) -> Value {
        let mut sections = String::new();
        let mut pending = Vec::new();
        let mut block = String::new();
        let flush = |sections: &mut String, pending: &mut Vec<&str>| {
            if !pending.is_empty() {
                sections.push_str(&format!("<p>{}</p>", pending.join("<br>")));
                pending.clear()
            }
        };
        for line in splitlines(text) {
            if block.is_empty() && (line.starts_with("<pre>") || line.starts_with("<blockquote>")) {
                flush(&mut sections, &mut pending);
                block = line[1..].split('>').next().unwrap().into()
            }
            if !block.is_empty() {
                sections.push_str(line);
                sections.push('\n');
                if line.contains(&format!("</{block}>")) {
                    block.clear()
                }
            } else if !line.is_empty() {
                pending.push(line)
            } else {
                flush(&mut sections, &mut pending)
            }
        }
        flush(&mut sections, &mut pending);
        for row in rows {
            if row.is_empty() {
                sections.push_str("<p>\u{a0}</p>");
                continue;
            }
            sections.push_str("<tg-button-row align=\"left\">");
            for (label, data) in row {
                sections.push_str(&format!(
                    "<tg-button type=\"callback_data\" data=\"{}\">{}</tg-button>",
                    escaped_attribute(data),
                    escape_html(label)
                ))
            }
            sections.push_str("</tg-button-row>")
        }
        json!({"html":sections,"skip_entity_detection":true})
    }
    async fn rich_upload(
        &self,
        page: Value,
        thread_id: Option<i64>,
        reply_markup: Value,
        reply_parameters: Value,
        files: Vec<Upload>,
    ) -> ApiResult<Value> {
        let bot = self
            .bot()
            .ok_or_else(|| Error::Api("Telegram bot unavailable".into()))?;
        let body = json!({"chat_id":self.chat_id(),"rich_message":page,"message_thread_id":thread_id,"reply_markup":reply_markup,"reply_parameters":reply_parameters});
        with_flood_wait(|| bot.call("sendRichMessage", body.clone(), files.clone())).await
    }
    pub async fn _send_rich_page(
        &self,
        page: Value,
        thread_id: Option<i64>,
        markup: Value,
        reply: Value,
    ) -> ApiResult<Value> {
        self.rich_upload(page, thread_id, markup, reply, vec![])
            .await
    }
    fn formatted_rejected(&self, error: &Error) {
        if matches!(error, Error::NotFound(_)) {
            self.state.lock().rich_supported = false
        }
        self.record(
            "debug",
            "telegram.formatted.rejected",
            error.description(),
            json!({}),
        )
    }
    pub async fn _bot_send(
        &self,
        text: &str,
        reply_markup: Value,
        opts: SendOptions,
    ) -> ApiResult<Option<i64>> {
        let (Some(bot), Some(chat_id)) = (self.bot(), self.chat_id()) else {
            return Ok(None);
        };
        if !self.is_running() {
            return Ok(None);
        }
        let thread_id = opts
            .thread_id
            .or_else(|| self.topics().map(|topics| topics.thread()))
            .filter(|id| *id != 0);
        let mut text = text.to_string();
        let mut last_id = None;
        if opts.prefer_rich && self.rich_messages() {
            let chunks = if opts.split && text.len() > RICH_TEXT_LIMIT {
                split_html_for_telegram(&text, RICH_TEXT_LIMIT / 4)
            } else {
                vec![text.clone()]
            };
            let mut failed = false;
            for (index, chunk) in chunks.iter().enumerate() {
                let last = index + 1 == chunks.len();
                let markup = if last {
                    reply_markup.clone()
                } else {
                    Value::Null
                };
                match self
                    ._send_rich_page(
                        self._rich_task_card(chunk, &[]),
                        thread_id,
                        markup,
                        opts.reply_parameters.clone(),
                    )
                    .await
                {
                    Ok(message) => {
                        last_id = message["message_id"].as_i64();
                        if opts.pace_last_chunk || !last {
                            sleep(SEND_INTERVAL).await
                        }
                    }
                    Err(error) if error.rich_rejected() => {
                        self.formatted_rejected(&error);
                        if last_id.is_some() {
                            text = chunks[index..].join("\n")
                        }
                        failed = true;
                        break;
                    }
                    Err(error) if unconfirmed(&error) => {
                        self.record(
                            "warning",
                            "telegram.formatted.unconfirmed",
                            error.description(),
                            json!({}),
                        );
                        return Ok(None);
                    }
                    Err(error) => return Err(error),
                }
            }
            if !failed {
                return Ok(last_id);
            }
        }
        let chunks = if opts.split {
            split_html_for_telegram(&text, MESSAGE_LIMIT)
        } else {
            vec![text]
        };
        for (index, chunk) in chunks.iter().enumerate() {
            let last = index + 1 == chunks.len();
            let markup = if last {
                reply_markup.clone()
            } else {
                Value::Null
            };
            let body = json!({"chat_id":chat_id,"text":chunk,"message_thread_id":thread_id,"disable_web_page_preview":true,"reply_markup":markup,"reply_parameters":opts.reply_parameters});
            let mut delays = [500, 1000].into_iter();
            loop {
                match bot.call("sendMessage", body.clone(), vec![]).await {
                    Ok(message) => {
                        last_id = message["message_id"].as_i64();
                        break;
                    }
                    Err(error) if !opts.retry => return Err(error),
                    Err(Error::RetryAfter { retry_after, .. }) => {
                        self.record(
                            "info",
                            "telegram.send.rate_limited",
                            "Telegram delivery postponed until the rate limit expires",
                            json!({"retry_after":retry_after.as_secs_f64()}),
                        );
                        sleep(retry_after).await;
                    }
                    Err(error) => {
                        if let Some(delay) = delays.next().filter(|_| unconfirmed(&error)) {
                            self.record(
                                "info",
                                "telegram.send.retrying",
                                "Retrying a Telegram message chunk after a temporary failure",
                                json!({"exception":error.to_string()}),
                            );
                            sleep(Duration::from_millis(delay)).await;
                            continue;
                        }
                        self.record(
                            "warning",
                            "telegram.send.direct_failed",
                            "Telegram message could not be fully delivered",
                            json!({"exception":error.to_string()}),
                        );
                        return Ok(None);
                    }
                }
            }
            if opts.pace_last_chunk || !last {
                sleep(SEND_INTERVAL).await
            }
        }
        Ok(last_id)
    }
    pub async fn send_immediate(
        &self,
        text: &str,
        markup: Value,
        split: bool,
    ) -> Response<Option<i64>> {
        Ok(self
            ._bot_send(
                text,
                markup,
                SendOptions {
                    pace_last_chunk: false,
                    split,
                    ..Default::default()
                },
            )
            .await?)
    }
    pub async fn say(&self, text: &str) -> Option<i64> {
        self.send_immediate(text, Value::Null, true)
            .await
            .unwrap_or_default()
    }
    pub async fn remove_reply_keyboard(&self) {
        let _ = self
            ._bot_send(
                &self.t("tgm.topic_keyboard_removed"),
                json!({"remove_keyboard":true}),
                SendOptions {
                    thread_id: Some(0),
                    pace_last_chunk: false,
                    ..Default::default()
                },
            )
            .await;
    }
    pub(crate) async fn show_button_card(
        &self,
        cb: Option<&Value>,
        text: &str,
        rows: &Rows,
    ) -> Response<()> {
        if let Some(cb) = cb {
            self.edit_message(id(&cb["message"]), text, Value::Null, true, rows)
                .await;
        } else {
            let thread = self.topics().map(|t| t.thread()).filter(|id| *id != 0);
            self._send_formatted_message(text, None, thread, rows)
                .await?;
        }
        Ok(())
    }
    async fn _send_formatted_message(
        &self,
        text: &str,
        rich: Option<&str>,
        thread_id: Option<i64>,
        rows: &[Vec<(String, String)>],
    ) -> Response<(Option<i64>, bool)> {
        if self.rich_messages() && self.bot().is_some() && self.chat_id().is_some() {
            let page = self._rich_task_card(rich.filter(|s| !s.is_empty()).unwrap_or(text), rows);
            match self
                ._send_rich_page(page, thread_id, Value::Null, Value::Null)
                .await
            {
                Ok(message) => return Ok((message["message_id"].as_i64(), true)),
                Err(error) if error.rich_rejected() => self.formatted_rejected(&error),
                Err(error) if unconfirmed(&error) => {
                    self.record(
                        "warning",
                        "telegram.formatted.unconfirmed",
                        error.description(),
                        json!({}),
                    );
                    return Ok((None, false));
                }
                Err(error) => return Err(error.into()),
            }
        }
        Ok((
            self._bot_send(
                text,
                if rows.is_empty() {
                    Value::Null
                } else {
                    build_inline_keyboard(rows)
                },
                SendOptions {
                    thread_id,
                    pace_last_chunk: rows.is_empty(),
                    prefer_rich: false,
                    ..Default::default()
                },
            )
            .await?,
            false,
        ))
    }
    async fn _edit_task_card(&self, message_id: i64, text: &str, rows: &Rows, rich: bool) -> bool {
        if !rich {
            let markup = if rows.is_empty() {
                Value::Null
            } else {
                build_inline_keyboard(rows)
            };
            return self
                .edit_message_text_by_id(message_id, text, markup, false)
                .await;
        }
        let (Some(bot), Some(chat)) = (self.bot(), self.chat_id()) else {
            return false;
        };
        let body = json!({"chat_id":chat,"message_id":message_id,"rich_message":self._rich_task_card(text,rows)});
        match with_flood_wait(|| bot.call("editMessageText", body.clone(), vec![])).await {
            Ok(_) => true,
            Err(error) if unchanged(&error) => true,
            Err(error) => {
                self.record(
                    "debug",
                    "telegram.card.edit_failed",
                    error.description(),
                    json!({}),
                );
                false
            }
        }
    }
    pub async fn edit_message_text_by_id(
        &self,
        message_id: i64,
        text: &str,
        markup: Value,
        prefer_rich: bool,
    ) -> bool {
        matches!(
            self.edit_message(message_id, text, markup, prefer_rich, &[])
                .await,
            EditReceipt::Rich | EditReceipt::Standard(_)
        )
    }

    async fn edit_message(
        &self,
        message_id: i64,
        text: &str,
        markup: Value,
        prefer_rich: bool,
        rows: &[Vec<(String, String)>],
    ) -> EditReceipt {
        let (Some(bot), Some(chat_id)) = (self.bot(), self.chat_id()) else {
            return EditReceipt::Unconfirmed;
        };
        if !self.is_running() {
            return EditReceipt::Unconfirmed;
        }
        if prefer_rich && self.rich_messages() {
            let body = json!({
                "chat_id":chat_id,
                "message_id":message_id,
                "rich_message":self._rich_task_card(text,rows),
                "reply_markup":markup,
            });
            match with_flood_wait(|| bot.call("editMessageText", body.clone(), vec![])).await {
                Ok(_) => return EditReceipt::Rich,
                Err(error) if unchanged(&error) => return EditReceipt::Rich,
                Err(error) if error.rich_rejected() => self.record(
                    "debug",
                    "telegram.formatted.edit_rejected",
                    error.description(),
                    json!({}),
                ),
                Err(error) => {
                    self.record(
                        "debug",
                        "telegram.edit.failed",
                        error.description(),
                        json!({}),
                    );
                    return EditReceipt::Unconfirmed;
                }
            }
        }
        let markup = if rows.is_empty() {
            markup
        } else {
            build_inline_keyboard(rows)
        };
        let mut chunks = split_html_for_telegram(text, MESSAGE_LIMIT).into_iter();
        let body = json!({
            "chat_id":chat_id,
            "message_id":message_id,
            "text":chunks.next().unwrap_or_default(),
            "disable_web_page_preview":true,
            "reply_markup":markup,
        });
        match bot.call("editMessageText", body, vec![]).await {
            Ok(_) => EditReceipt::Standard(chunks),
            Err(error) if unchanged(&error) => EditReceipt::Standard(chunks),
            Err(error) => {
                self.record(
                    "debug",
                    "telegram.edit.failed",
                    &format!("Telegram edit failed: {error}"),
                    json!({"exception":error.to_string()}),
                );
                if error.rich_rejected() {
                    EditReceipt::Rejected
                } else {
                    EditReceipt::Unconfirmed
                }
            }
        }
    }

    pub async fn replace_message_text(&self, message_id: i64, text: &str) {
        self.replace_in_thread(message_id, text, None).await
    }

    async fn replace_in_thread(&self, message_id: i64, text: &str, thread_id: Option<i64>) {
        let mut pages = if self.rich_messages() && text.len() > RICH_TEXT_LIMIT {
            split_html_for_telegram(text, MESSAGE_LIMIT)
        } else {
            vec![text.into()]
        }
        .into_iter();
        let Some(first) = pages.next() else { return };
        let receipt = self
            .edit_message(message_id, &first, Value::Null, true, &[])
            .await;
        // A standard edit applies just its first chunk. Only send the rest
        // after positive confirmation; a lost reply may already be visible.
        let (tail, prefer_rich) = match receipt {
            EditReceipt::Rich => (Vec::new().into_iter(), true),
            EditReceipt::Standard(tail) => (tail, false),
            EditReceipt::Rejected => (vec![first].into_iter(), false),
            EditReceipt::Unconfirmed => return,
        };
        for chunk in tail.chain(pages) {
            let options = SendOptions {
                pace_last_chunk: false,
                thread_id,
                prefer_rich,
                ..Default::default()
            };
            if !matches!(
                self._bot_send(&chunk, Value::Null, options).await,
                Ok(Some(_))
            ) {
                break;
            }
        }
    }
    async fn bounded_call(&self, method: &str, body: Value) -> Response<Value> {
        let bot = self.bot().ok_or("Telegram bot unavailable")?;
        Ok(
            timeout(Duration::from_secs(2), bot.call(method, body, vec![]))
                .await
                .map_err(|e| e.to_string())??,
        )
    }
    pub async fn pin_message_by_id(&self, message_id: i64) -> bool {
        if !self.is_running() || self.bot().is_none() || self.chat_id().is_none() {
            return false;
        }
        if let Err(error)=self.bounded_call("pinChatMessage",json!({"chat_id":self.chat_id(),"message_id":message_id,"disable_notification":true})).await{
            self.record("debug","telegram.pin.failed",&format!("Telegram pin failed: {error}"),json!({"exception":error}));return false
        }
        true
    }
    pub async fn edit_inline_message(&self, cb: &Value, text: &str, markup: Value) {
        if self.rich_messages() {
            self.edit_message_text_by_id(id(&cb["message"]), text, markup, true)
                .await;
            return;
        }
        let chunk = split_html_for_telegram(text, MESSAGE_LIMIT).remove(0);
        if let Some(bot) = self.bot() {
            let body = json!({"chat_id":self.chat_id(),"message_id":id(&cb["message"]),"text":chunk,"disable_web_page_preview":true,"reply_markup":markup});
            if let Err(error) = bot.call("editMessageText", body, vec![]).await {
                self.record(
                    "debug",
                    "telegram.inline_edit.failed",
                    &format!("Telegram inline edit failed: {error}"),
                    json!({"exception":error.to_string()}),
                )
            }
        }
    }
    pub async fn answer_callback(&self, cb: &Value, text: &str, show_alert: bool) {
        if let Err(error)=self.bounded_call("answerCallbackQuery",json!({"callback_query_id":cb["id"],"text":(!text.is_empty()).then_some(text),"show_alert":show_alert})).await{
            self.record("debug","telegram.callback.answer_failed",&format!("Telegram callback answer failed: {error}"),json!({"exception":error}))
        }
    }
    async fn _resolve_approval(&self, data: &str, cb: &Value) {
        let (verb, approval_id) = data.split_once(':').unwrap_or((data, ""));
        let allowed = verb == "approve";
        let entry = self.state.lock().pending_approvals.remove(approval_id);
        let (icon, key) = if allowed {
            ("✅", "tgm.permission_allowed")
        } else {
            ("✗", "tgm.permission_denied")
        };
        let label = self.t(key);
        let Some((sender, message_id)) = entry else {
            self.answer_callback(cb, "", false).await;
            return;
        };
        let _ = sender.send(allowed);
        self.answer_callback(cb, &format!("{icon} {label}"), false)
            .await;
        if let Some(message_id) = message_id {
            if let Some(bot) = self.bot() {
                if let Err(error) = bot
                    .call(
                        "editMessageReplyMarkup",
                        json!({"chat_id":self.chat_id(),"message_id":message_id}),
                        vec![],
                    )
                    .await
                {
                    self.record(
                        "debug",
                        "telegram.approval.update_failed",
                        &format!("Telegram approval message update failed: {error}"),
                        json!({"exception":error.to_string()}),
                    );
                    return;
                }
                self.edit_message_text_by_id(
                    message_id,
                    &format!("{icon} <b>{label}</b>"),
                    Value::Null,
                    true,
                )
                .await;
            }
        }
    }
    async fn _send_approval_message(
        &self,
        text: &str,
        approval_id: &str,
    ) -> ApiResult<Option<i64>> {
        let markup = build_inline_keyboard(&[vec![
            (
                self.t("tgm.permission_allow"),
                format!("approve:{approval_id}"),
            ),
            (self.t("tgm.permission_deny"), format!("deny:{approval_id}")),
        ]]);
        let thread_id = self.state.lock().draft_thread;
        self._bot_send(
            text,
            markup,
            SendOptions {
                thread_id,
                ..Default::default()
            },
        )
        .await
    }
    pub async fn request_approval(&self, text: &str, limit: Duration) -> Option<bool> {
        if !self.is_running() || self.bot().is_none() {
            return None;
        }
        let approval_id = format!("{:016x}", rand::random::<u64>());
        let (tx, rx) = oneshot::channel();
        self.state
            .lock()
            .pending_approvals
            .insert(approval_id.clone(), (tx, None));
        struct Clear<'a>(&'a TelegramBridge, &'a str);
        impl Drop for Clear<'_> {
            fn drop(&mut self) {
                self.0.state.lock().pending_approvals.remove(self.1);
            }
        }
        let _clear = Clear(self, &approval_id);
        let result = match timeout(
            Duration::from_secs(10),
            self._send_approval_message(text, &approval_id),
        )
        .await
        {
            Ok(Ok(Some(message_id))) => {
                if let Some(entry) = self.state.lock().pending_approvals.get_mut(&approval_id) {
                    entry.1 = Some(message_id)
                }
                timeout(limit, rx).await
            }
            Ok(_) => return None,
            Err(e) => Err(e),
        };
        match result {
            Ok(answer) => answer.ok(),
            Err(_) => {
                self.record(
                    "info",
                    "telegram.approval.timed_out",
                    &format!("Telegram approval timed out: id={approval_id}"),
                    json!({"approval_id":approval_id}),
                );
                None
            }
        }
    }
    pub async fn schedule_queue_notice(&self, message_id: i64) {
        let this = self.clone();
        let task = tokio::spawn(super::topics::inherit(async move {
            this.show_queued_message(message_id).await
        }));
        self.state.lock().worker(task)
    }
    pub async fn show_queued_message(&self, message_id: i64) {
        let Some(bot) = self.bot() else { return };
        let Some(pending) = self
            .hooks
            .lock()
            .is_message_pending
            .clone()
            .filter(|f| f(message_id))
        else {
            return;
        };
        let markup = build_inline_keyboard(&[vec![(
            self.t("tgm.queue_cancel"),
            format!("queue:cancel:{message_id}"),
        )]]);
        let thread_id = self.state.lock().incoming_threads.get(&message_id).copied();
        let options = SendOptions {
            thread_id,
            pace_last_chunk: false,
            retry: false,
            reply_parameters: json!({"message_id":message_id}),
            ..Default::default()
        };
        let result = timeout(
            Duration::from_secs(2),
            self._bot_send(&self.t("tgm.message_queued"), markup, options),
        )
        .await;
        match result {
            Ok(Ok(Some(notice_id))) if self.bot().is_some_and(|old| Arc::ptr_eq(&old, &bot)) => {
                self.state
                    .lock()
                    .queue_notices
                    .insert(message_id, notice_id);
                if !pending(message_id) {
                    self.clear_queued_message(message_id).await
                }
            }
            Ok(Ok(_)) => {}
            other => self.record(
                "warning",
                "telegram.queue.notice_failed",
                "Could not show the Telegram queue control",
                json!({"exception":format!("{other:?}"),"message_id":message_id}),
            ),
        }
    }
    pub async fn clear_queued_message(&self, message_id: i64) {
        let Some(notice) = self.state.lock().queue_notices.remove(&message_id) else {
            return;
        };
        if self.bot().is_none() {
            return;
        }
        if let Err(error) = self
            .bounded_call(
                "editMessageReplyMarkup",
                json!({"chat_id":self.chat_id(),"message_id":notice}),
            )
            .await
        {
            self.record(
                "warning",
                "telegram.queue.clear_failed",
                "Could not remove the Telegram queue control",
                json!({"exception":error,"message_id":message_id}),
            )
        }
    }
    pub async fn cancel_queued_message(&self, cb: &Value) -> Response<()> {
        let source_id = {
            let mut d = self.state.lock();
            let source = d.queue_notices.iter().find_map(|(&source, &notice)| {
                (notice == id(&cb["message"]) && cb["data"] == format!("queue:cancel:{source}"))
                    .then_some(source)
            });
            if let Some(source) = source {
                d.queue_notices.remove(&source);
            }
            source
        };
        let cancel = self.hooks.lock().cancel_pending_message.clone();
        let Some(source) = source_id.filter(|source| cancel.is_some_and(|cancel| cancel(*source)))
        else {
            self.answer_callback(cb, &self.t("tgm.message_not_pending"), false)
                .await;
            return Ok(());
        };
        self.state.lock().incoming_threads.remove(&source);
        self.answer_callback(cb, "", false).await;
        let bot = self.bot().ok_or("Telegram bot unavailable")?;
        bot.call(
            "editMessageReplyMarkup",
            json!({"chat_id":self.chat_id(),"message_id":id(&cb["message"])}),
            vec![],
        )
        .await?;
        self._bot_send(
            &self.t("tgm.message_cancelled"),
            Value::Null,
            SendOptions {
                pace_last_chunk: false,
                thread_id: self.reply_thread(),
                reply_parameters: json!({"message_id":source}),
                ..Default::default()
            },
        )
        .await?;
        Ok(())
    }
}
impl InlineMenuBridge for TelegramBridge {
    fn send_immediate<'a>(&'a self, text: &'a str, markup: Value) -> BoxFuture<'a, Response<()>> {
        Box::pin(async move { self.send_immediate(text, markup, true).await.map(|_| ()) })
    }
    fn edit_inline_message<'a>(
        &'a self,
        cb: &'a Value,
        text: &'a str,
        markup: Value,
    ) -> BoxFuture<'a, Response<()>> {
        Box::pin(async move {
            self.edit_inline_message(cb, text, markup).await;
            Ok(())
        })
    }
}
impl ApprovalBridge for TelegramBridge {
    fn is_running(&self) -> bool {
        self.is_running()
    }
    fn localization(&self) -> Localization<'_> {
        self.localization()
    }
    fn request_approval<'a>(&'a self, text: &'a str) -> BoxFuture<'a, Option<bool>> {
        Box::pin(self.request_approval(text, Duration::from_secs(300)))
    }
}
impl InputBridge for TelegramBridge {
    fn current_thread(&self) -> Option<i64> {
        self.topics().map(|t| t.thread())
    }
    fn send_immediate<'a>(
        &'a self,
        text: &'a str,
        markup: Value,
    ) -> BoxFuture<'a, Response<Option<i64>>> {
        Box::pin(self.send_immediate(text, markup, true))
    }
    fn send(&self, text: String, bypass_silent: bool) {
        self.send(text, bypass_silent)
    }
    fn edit_message_text_by_id<'a>(
        &'a self,
        message_id: i64,
        text: &'a str,
    ) -> BoxFuture<'a, Response<()>> {
        Box::pin(async move {
            self.edit_message_text_by_id(message_id, text, Value::Null, true)
                .await;
            Ok(())
        })
    }
    fn delete_message(&self, message_id: i64) -> BoxFuture<'_, Response<()>> {
        Box::pin(async move {
            self.delete_message(message_id).await;
            Ok(())
        })
    }
    fn download_document<'a>(&'a self, document: &'a Value) -> BoxFuture<'a, Response<Vec<u8>>> {
        Box::pin(self.download_document(document))
    }
}
impl crate::core::ports::interaction::FileDeliveryPort for TelegramBridge {
    fn can_send_files(&self) -> bool {
        self.can_send_files()
    }
    fn send_files<'a>(
        &'a self,
        paths: Vec<PathBuf>,
        as_photo: bool,
        rich_text: &'a str,
    ) -> BoxFuture<'a, Response<Vec<i64>>> {
        Box::pin(async move { self.send_files(&paths, as_photo, rich_text).await })
    }
}

fn attachment(identifier: &str, kind: &str, file: &str) -> Value {
    json!({"id":identifier,"media":{"type":kind,"media":file}})
}
fn file_error(error: Error) -> String {
    if unconfirmed(&error) {
        "Telegram did not confirm delivery. Check the chat before retrying".into()
    } else {
        error.into()
    }
}
impl TelegramBridge {
    pub fn can_send_files(&self) -> bool {
        let d = self.state.lock();
        d.running && !d.stopping && d.bot.is_some() && d.chat_id.is_some()
    }
    async fn _send_rich_files(
        &self,
        paths: &[PathBuf],
        as_photo: bool,
        text: &str,
    ) -> Response<Option<i64>> {
        let mut markup = String::new();
        if !text.is_empty() {
            let (pages, overflow) = rich_answer(text, false);
            if pages.len() != 1 || overflow {
                return Ok(None);
            }
            markup = field(&pages[0], "markdown").into();
        }
        let mut keys = vec![];
        for (index, path) in paths.iter().enumerate() {
            let target = crate::application::workspace_context::checked_path(
                &path.canonicalize().map_err(|e| e.to_string())?,
            )
            .map_err(|e| e.to_string())?;
            let metadata = target.metadata().map_err(|e| e.to_string())?;
            if !metadata.is_file() {
                return Err(format!("Not a regular file: {}", target.display()));
            }
            let modified = metadata
                .modified()
                .map_err(|e| e.to_string())?
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos();
            keys.push((target, modified, metadata.len(), as_photo));
            let tag = if as_photo {
                format!(r#"<img src="tg://photo?id=artifact-{index}">"#)
            } else {
                format!(r#"<tg-document src="tg://document?id=artifact-{index}"></tg-document>"#)
            };
            let caption = escape_html(path.file_name().unwrap_or_default().to_string_lossy());
            markup.push_str(&format!(
                "\n\n<figure>{tag}<figcaption>{caption}</figcaption></figure>"
            ));
        }
        if paths.len() == 1 {
            let label = escape_html(self.t("tgm.copy_artifact_name"));
            let name = escaped_attribute(
                &paths[0]
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .chars()
                    .take(256)
                    .collect::<String>(),
            );
            markup.push_str(&format!("\n\n<tg-button-row><tg-button type=\"copy_text\" text=\"{name}\">{label}</tg-button></tg-button-row>"))
        }
        let kind = if as_photo { "photo" } else { "document" };
        let mut retry = false;
        let message = loop {
            let mut media = vec![];
            let mut files = vec![];
            for (index, key) in keys.iter().enumerate() {
                let identifier = format!("artifact-{index}");
                let cached = if retry {
                    None
                } else {
                    self.state.lock().media_ids.get(key).cloned()
                };
                let file = if let Some(cached) = cached {
                    cached
                } else {
                    files.push(Upload::path(&identifier, &key.0)?);
                    format!("attach://{identifier}")
                };
                media.push(attachment(&identifier, kind, &file));
            }
            let page = json!({"markdown":markup,"media":media,"skip_entity_detection":true});
            match self
                .rich_upload(page, self.reply_thread(), Value::Null, Value::Null, files)
                .await
            {
                Ok(message) => break message,
                Err(error) if error.rich_rejected() => {
                    let mut d = self.state.lock();
                    if !retry && keys.iter().any(|key| d.media_ids.contains_key(key)) {
                        for key in &keys {
                            d.media_ids.shift_remove(key);
                        }
                        retry = true;
                        continue;
                    }
                    drop(d);
                    self.record(
                        "debug",
                        "telegram.rich.artifact_rejected",
                        error.description(),
                        json!({}),
                    );
                    return Ok(None);
                }
                Err(error) => return Err(file_error(error)),
            }
        };
        let blocks = array(&message["rich_message"]["blocks"])
            .iter()
            .filter(|b| b["type"] == kind)
            .collect::<Vec<_>>();
        if blocks.len() >= keys.len() {
            let mut d = self.state.lock();
            for (key, block) in keys.iter().zip(&blocks[blocks.len() - keys.len()..]) {
                let file = if as_photo {
                    array(&block["photo"]).last()
                } else {
                    block.get("document")
                };
                if let Some(id) = file.and_then(|v| v["file_id"].as_str()) {
                    d.media_ids.insert(key.clone(), id.into());
                }
            }
            while d.media_ids.len() > 256 {
                d.media_ids.shift_remove_index(0);
            }
        }
        Ok(message["message_id"].as_i64())
    }
    pub async fn send_files(
        &self,
        paths: &[PathBuf],
        as_photo: bool,
        rich_text: &str,
    ) -> Response<Vec<i64>> {
        let Some(bot) = self.bot().filter(|_| self.can_send_files()) else {
            return Err("Telegram bot is not connected".into());
        };
        if paths.is_empty() {
            return Err("Expected at least one file".into());
        }
        let visible = without_infographics(rich_text);
        let rich_text = visible.trim();
        if self.rich_messages() {
            if let Some(id) = self._send_rich_files(paths, as_photo, rich_text).await? {
                return Ok(vec![id; paths.len()]);
            }
        }
        let thread_id = self.reply_thread();
        if !rich_text.is_empty() {
            let text = mirror::format_assistant(rich_text, false, &*self.services.settings)
                .unwrap_or_default();
            self._bot_send(
                &text,
                Value::Null,
                SendOptions {
                    thread_id,
                    ..Default::default()
                },
            )
            .await
            .map_err(file_error)?;
        }
        let mut body = json!({"chat_id":self.chat_id(),"message_thread_id":thread_id});
        let mut files = vec![];
        let album = as_photo && paths.len() > 1;
        let method = if album {
            let mut media = vec![];
            for (index, path) in paths.iter().enumerate() {
                let name = format!("image{index}");
                files.push(Upload::path(&name, path)?);
                media.push(json!({"type":"photo","media":format!("attach://{name}")}))
            }
            body["media"] = media.into();
            "sendMediaGroup"
        } else {
            let (name, method) = if as_photo {
                ("photo", "sendPhoto")
            } else {
                ("document", "sendDocument")
            };
            files.push(Upload::path(name, &paths[0])?);
            method
        };
        let result = bot.call(method, body, files).await.map_err(file_error)?;
        let messages = if album {
            array(&result)
        } else {
            std::slice::from_ref(&result)
        };
        let ids = messages
            .iter()
            .filter_map(|m| m["message_id"].as_i64())
            .collect::<Vec<_>>();
        if ids.len() != paths.len() {
            return Err("Telegram returned an unexpected number of message IDs. Check the chat before retrying".into());
        }
        Ok(ids)
    }
    pub async fn download_document(&self, document: &Value) -> Response<Vec<u8>> {
        let bot = self.bot().ok_or("Telegram bot is not connected")?;
        let path = bot
            .get_file(field(document, "file_id"))
            .await?
            .ok_or("Telegram did not provide a document download path")?;
        Ok(bot.download(&path).await?)
    }
    pub async fn send_document(
        &self,
        content: Vec<u8>,
        filename: &str,
        thread_id: Option<i64>,
        reply_to: Option<i64>,
    ) -> Response<()> {
        let (Some(bot), Some(chat_id)) = (self.bot(), self.chat_id()) else {
            return Err("Telegram bot is not connected".into());
        };
        let thread = thread_id.or_else(|| self.topics().and_then(|_| self.reply_thread()));
        let reply = reply_to
            .map(|message_id| json!({"message_id":message_id}))
            .unwrap_or_default();
        let file = Upload::new("document", filename, content);
        if self.rich_messages() && reply_to.is_none() {
            let page = json!({"html":r#"<tg-document src="tg://document?id=document"></tg-document>"#,"media":[attachment("document","document","attach://document")]});
            match self
                .rich_upload(page, thread, Value::Null, reply.clone(), vec![file.clone()])
                .await
            {
                Ok(_) => return Ok(()),
                Err(error) if error.rich_rejected() => self.record(
                    "debug",
                    "telegram.rich.document_rejected",
                    error.description(),
                    json!({}),
                ),
                Err(error) => return Err(error.into()),
            }
        }
        let body = json!({"chat_id":chat_id,"message_thread_id":thread,"reply_parameters":reply});
        with_flood_wait(|| bot.call("sendDocument", body.clone(), vec![file.clone()])).await?;
        Ok(())
    }
    pub async fn send_photo(
        &self,
        image: Vec<u8>,
        caption: &str,
        message_id: Option<i64>,
    ) -> Option<i64> {
        let (Some(bot), Some(chat_id)) = (self.bot(), self.chat_id()) else {
            return None;
        };
        if !self.is_running() {
            return None;
        }
        let photo = Upload::new("photo", "screen.png", image);
        let thread = self.topics().and_then(|_| self.reply_thread());
        let result:ApiResult<Option<i64>>=async{
            if self.rich_messages(){
                let tag=format!(r#"<figure><img src="tg://photo?id=screenshot"><figcaption>{}</figcaption></figure>"#,escape_html(caption));
                let page=json!({"html":tag,"media":[attachment("screenshot","photo","attach://photo")]});
                let result=if let Some(id)=message_id{
                    bot.call("editMessageText",json!({"chat_id":chat_id,"message_id":id,"rich_message":page}),vec![photo.clone()]).await
                }else{self.rich_upload(page,thread,Value::Null,Value::Null,vec![photo.clone()]).await};
                match result{
                    Ok(message)=>return Ok(message_id.or_else(||message["message_id"].as_i64())),
                    Err(error) if error.rich_rejected()=>{
                        if unchanged(&error){return Ok(message_id)}
                        self.record("debug","telegram.rich.photo_rejected",error.description(),json!({}))
                    }
                    Err(error)=>return Err(error),
                }
            }
            if let Some(id)=message_id{
                let body=json!({"chat_id":chat_id,"message_id":id,"media":{"type":"photo","media":"attach://photo","caption":caption}});
                match bot.call("editMessageMedia",body,vec![photo.clone()]).await{
                    Ok(_)=>return Ok(message_id),
                    Err(Error::BadRequest(message))=>{
                        let desc=message.to_lowercase();
                        if desc.contains("message is not modified"){return Ok(message_id)}
                        if !desc.contains("message to edit not found")&&!desc.contains("message can't be edited"){return Err(Error::BadRequest(message))}
                    }
                    Err(error)=>return Err(error)
                }
            }
            let value=bot.call("sendPhoto",json!({"chat_id":chat_id,"message_thread_id":thread,"caption":(!caption.is_empty()).then_some(caption)}),vec![photo]).await?;
            Ok(value["message_id"].as_i64())
        }.await;
        match result {
            Ok(id) => id,
            Err(error) => {
                self.record(
                    "warning",
                    "telegram.photo.send_failed",
                    &format!("Telegram photo send failed: {error}"),
                    json!({"exception":error.to_string()}),
                );
                None
            }
        }
    }
}
struct TypingScope {
    bridge: TelegramBridge,
    id: u64,
    timer: JoinHandle<()>,
    active: Arc<Mutex<bool>>,
}
impl Drop for TypingScope {
    fn drop(&mut self) {
        self.timer.abort();
        *self.active.lock() = false;
        let removed = self
            .bridge
            .state
            .lock()
            .typing_scopes
            .shift_remove(&self.id)
            .is_some();
        if removed {
            self.bridge._sync_typing()
        }
    }
}
impl TelegramBridge {
    fn flag(&self, key: &str, default: bool) -> bool {
        truthy(&self.services.settings.get(key, default.into()))
    }
    pub fn silent_mode(&self) -> bool {
        self.flag("telegram_silent_mode", false)
    }
    pub fn is_silent_turn(&self) -> bool {
        self.agent_busy() && self.silent_mode()
    }
    pub fn silent_tool_dump(&self) -> bool {
        self.flag("telegram_silent_tool_dump", true)
    }
    pub fn answer_only(&self) -> bool {
        self.silent_mode() && !self.silent_tool_dump()
    }
    pub fn set_silent_tool_dump(&self, enabled: bool) -> Response<()> {
        if enabled && self.agent_busy() && self.answer_only() {
            self.discard_stream()
        }
        self.services
            .settings
            .set_value("telegram_silent_tool_dump", enabled.into())?;
        if !enabled {
            self.state.lock().silent_buffer.clear()
        }
        Ok(())
    }
    pub async fn set_silent_mode(&self, enabled: bool) -> Response<()> {
        self.services
            .settings
            .set_value("telegram_silent_mode", enabled.into())?;
        self.discard_stream();
        if !enabled {
            self._flush_silent_buffer()
        }
        Ok(())
    }
    fn _flush_silent_buffer(&self) {
        let mut d = self.state.lock();
        for item in std::mem::take(&mut d.silent_buffer) {
            d.queue(item)
        }
        if let Some(answer) = d.buffered_answer.take() {
            d.queue(Outgoing::Answer(answer))
        }
    }
    fn _typing_active(&self, d: &Transport) -> bool {
        d.running
            && !d.stopping
            && !(d.agent_busy && self.silent_mode())
            && (d.typing_requested || !d.typing_scopes.is_empty())
    }
    fn _sync_typing(&self) {
        let mut d = self.state.lock();
        if !self._typing_active(&d) {
            if let Some(task) = d.typing.take() {
                task.abort()
            }
            return;
        }
        let (Some(bot), Some(chat_id), Some(handle)) = (
            d.bot.clone(),
            d.chat_id,
            d.runtime
                .clone()
                .or_else(|| tokio::runtime::Handle::try_current().ok()),
        ) else {
            return;
        };
        if d.typing.as_ref().is_some_and(|t| !t.is_finished()) {
            return;
        }
        let this = self.clone();
        // Abort is cooperative. A replacement task must not enter the Bot API
        // before the previous send future and its transport guards have dropped.
        let flight = d.typing_flight.clone();
        d.typing = Some(handle.spawn(async move {
            let _guard = flight.lock().await;
            this._run_typing(bot, chat_id).await
        }));
    }
    async fn _run_typing(&self, bot: Arc<dyn TelegramApi>, chat_id: i64) {
        loop {
            let (retry_at, thread) = {
                let d = self.state.lock();
                if !self._typing_active(&d) {
                    return;
                }
                (
                    d.typing_retry_at,
                    d.typing_scopes
                        .last()
                        .map(|(_, thread)| *thread)
                        .unwrap_or(d.draft_thread),
                )
            };
            if let Some(time) = retry_at.filter(|t| *t > Instant::now()) {
                tokio::time::sleep_until(time).await;
                continue;
            }
            match bot
                .call(
                    "sendChatAction",
                    json!({"chat_id":chat_id,"message_thread_id":thread,"action":"typing"}),
                    vec![],
                )
                .await
            {
                Ok(_) => {}
                Err(Error::RetryAfter { retry_after, .. }) => {
                    self.state.lock().typing_retry_at =
                        Some(Instant::now() + retry_after.max(Duration::from_secs(4)));
                    continue;
                }
                Err(error) => self.record(
                    "debug",
                    "telegram.typing.action_failed",
                    &format!("Не удалось отправить индикатор печати в Telegram: {error}"),
                    json!({"exception":error.to_string()}),
                ),
            }
            sleep(Duration::from_secs(4)).await;
        }
    }
    fn _typing_action(&self, thread: Option<i64>) -> Option<TypingScope> {
        if self.is_silent_turn() {
            return None;
        }
        let thread = thread.or_else(|| self.topics().and_then(|_| self.reply_thread()));
        let this = self.clone();
        let id = rand::random::<u64>();
        let active = Arc::new(Mutex::new(true));
        let running = active.clone();
        let timer = tokio::spawn(async move {
            sleep(Duration::from_secs(1)).await;
            let running = running.lock();
            if !*running {
                return;
            }
            {
                let mut d = this.state.lock();
                if !d.running || d.stopping {
                    return;
                }
                d.typing_scopes.insert(id, thread);
            }
            this._sync_typing()
        });
        Some(TypingScope {
            bridge: self.clone(),
            id,
            timer,
            active,
        })
    }
    fn _set_typing_requested(&self, requested: bool) {
        {
            let mut d = self.state.lock();
            if !d.running || d.stopping {
                return;
            }
            d.typing_requested = requested
        }
        self._sync_typing()
    }
    pub fn start_typing(&self) {
        self._set_typing_requested(true)
    }
    pub fn stop_typing(&self) {
        self._set_typing_requested(false)
    }
    async fn attachment_download_notice(&self) -> Option<i64> {
        self.say(&escape_html(self.t("chat.attachment_downloading")))
            .await
    }
    async fn _voice_text(&self, message: &Value, voice: &Value) -> String {
        let key = value_text(
            &self
                .services
                .settings
                .get("groq_transcription_api_key", "".into()),
        )
        .trim()
        .to_string();
        let Some(transcribe) = self.transcribe_voice.clone().filter(|_| !key.is_empty()) else {
            self.say(&self.t("tgm.voice_not_configured")).await;
            return String::new();
        };
        let result: Response<String> = async {
            let _guard = self._typing_action(thread(message));
            let notice = self.attachment_download_notice().await;
            let download: Response<(PathBuf, Vec<u8>)> = async {
                let bot = self.bot().ok_or("Telegram bot unavailable")?;
                let path = bot
                    .get_file(field(voice, "file_id"))
                    .await?
                    .ok_or("Telegram returned no path for the voice message")?;
                let bytes = bot.download(&path).await?;
                Ok((path.into(), bytes))
            }
            .await;
            if let Some(notice) = notice {
                self.delete_message(notice).await
            }
            let (mut path, bytes) = download?;
            if matches!(
                path.extension()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_lowercase()
                    .as_str(),
                "oga" | "opus"
            ) {
                path.set_extension("ogg");
            }
            transcribe(
                key,
                path.file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into_owned(),
                bytes,
            )
            .await
        }
        .await;
        match result {
            Ok(text) => {
                if text.is_empty() {
                    self.say(&self.t("tgm.voice_empty")).await;
                }
                text
            }
            Err(_) => {
                self.record(
                    "warning",
                    "telegram.voice.transcription_failed",
                    "Telegram voice message could not be transcribed",
                    json!({"error_type":"TranscriptionError"}),
                );
                self.say(&self.t("tgm.voice_transcription_failed")).await;
                String::new()
            }
        }
    }
    fn fit(&self, text: &str, budget: usize) -> String {
        fit_head(text, Some(budget), |n| {
            Ok(self.translate("tgm.lines_more", json!({"n":n})))
        })
        .unwrap_or_default()
    }
    async fn _reply_to_direct_input(&self, command: &str, run_shell: RunShell) {
        let mut failure = "chat.direct_file_failed";
        let result: Response<Option<ToolResult>> = async {
            let _typing = self._typing_action(None);
            let dir = self.services.runtime()?.working_directory();
            let text = command.to_string();
            let path = tokio::task::spawn_blocking(move || direct_file(&text, &dir))
                .await
                .map_err(|e| e.to_string())?
                .map_err(|e| e.to_string())?;
            if let Some(path) = path {
                self.send_files(&[path], false, "").await?;
                return Ok(None);
            }
            failure = "tgm.turn_failed";
            run_shell(command.into()).await.map(Some)
        }
        .await;
        let result = match result {
            Ok(None) => return,
            Ok(Some(result)) => result,
            Err(error) => {
                self.record(
                    "warning",
                    "telegram.direct_input_failed",
                    "Не удалось обработать прямой ввод из Telegram",
                    json!({"exception":error}),
                );
                self.say(&escape_html(self.t(failure))).await;
                return;
            }
        };
        let invocation = self.fit(&format!("!{command}"), 400);
        let status = self.translate("tgm.exit_code", json!({"code":result.exit_code}));
        let header = format!(
            "<pre>{}</pre>\n<b>{}</b>",
            escape_html(invocation),
            escape_html(status)
        );
        if result.output.is_empty() {
            self.say(&header).await;
            return;
        }
        if result.output.chars().count() < MESSAGE_LIMIT {
            let text = format!("{header}\n<pre>{}</pre>", escape_html(&result.output));
            if text.encode_utf16().count() <= MESSAGE_LIMIT {
                self.say(&text).await;
                return;
            }
        }
        if self.say(&header).await.is_none() {
            return;
        }
        if let Err(error) = self
            .send_document(result.output.into_bytes(), "shell-output.txt", None, None)
            .await
        {
            self.record(
                "warning",
                "telegram.shell.output_failed",
                "Could not deliver the shell output document",
                json!({"exception":error}),
            );
            self.say(&escape_html(self.t("tgm.shell_output_failed")))
                .await;
        }
    }
}
impl TelegramBridge {
    pub fn send(&self, text: impl Into<String>, bypass_silent: bool) {
        self.send_with(text.into(), Value::Null, bypass_silent, false)
    }
    pub fn send_with(&self, text: String, markup: Value, bypass_silent: bool, tool_result: bool) {
        if text.trim().is_empty() {
            return;
        }
        let thread_id = self.topics().and_then(|_| self.reply_thread());
        let mut d = self.state.lock();
        if !d.running || d.stopping || d.send_queue.is_none() {
            return;
        }
        let item = Outgoing::Message(text, markup, thread_id);
        if d.agent_busy && self.silent_mode() && !bypass_silent {
            if tool_result && self.silent_tool_dump() {
                d.silent_buffer.push(item)
            }
            return;
        }
        d.queue(item)
    }
    pub fn buffer_silent_answer(&self, text: &str, cancelled: bool) {
        let Some(answer) = Answer::from_model(text, cancelled) else {
            return;
        };
        if answer.cancelled && answer.text.is_empty() && self.state.lock().buffered_answer.is_some()
        {
            return;
        }
        self.finish_stream(Some(answer), None, true)
    }
    pub fn send_session_history(&self, session: &SharedSession) -> Response<()> {
        if !self.can_send_files() {
            return Ok(());
        }
        let (tasks, title) = {
            let s = session.lock();
            let dir = self.services.sessions()?.location(&s, false)?;
            let tasks = session_history(&s, &dir, &self.localization())?;
            let title = if s.title.is_empty() {
                s.id.clone()
            } else {
                s.title.clone()
            };
            (tasks, title)
        };
        if tasks.is_empty() {
            self.send(
                self.translate("tgm.session_switched", json!({"title":escape_html(title)})),
                true,
            )
        }
        for task in tasks {
            self.state.lock().queue(Outgoing::Archived(task))
        }
        Ok(())
    }
    pub fn send_tool_result(&self, call: &ToolCall, result: &ToolResult) {
        let mut d = self.state.lock();
        if !d.running || d.stopping || d.send_queue.is_none() {
            return;
        }
        let tool = Outgoing::Tool(ToolMessage {
            call: call.clone(),
            result: result.clone(),
            thread_id: d.draft_thread,
        });
        if d.agent_busy && self.silent_mode() {
            if self.silent_tool_dump() {
                d.silent_buffer.push(tool)
            }
        } else {
            d.queue(tool)
        }
    }
    async fn _send_tool_message(&self, tool: ToolMessage) -> Response<()> {
        let ToolMessage {
            call,
            result,
            thread_id,
        } = tool;
        let record = ToolExecutionRecord {
            call: call.clone(),
            result: result.clone(),
            ..Default::default()
        }
        .to_dict();
        let report =
            serde_json::to_vec_pretty(&json!({"call":record["call"],"result":record["result"]}))
                .map_err(|e| e.to_string())?;
        let filename = format!("{}.json", call.tool_name);
        let l = self.localization();
        if self.rich_messages() {
            let counter = self.services.session()?.lock().token_counter.clone();
            let heading = mirror::format_tool_heading(&call, &result, &*counter, &l);
            let mut markup = format!("<p>{}</p>", escape_html(heading));
            let document = r#"<tg-document src="tg://document?id=tool-record"></tg-document>"#;
            let mut overhead = markup.len() + document.len();
            let mut rendered = vec![];
            for (key, text) in [
                ("tgm.tool_parameters", mirror::format_tool_parameters(&call)),
                ("tgm.tool_output", result.output.clone()),
            ] {
                let opening = format!(
                    "<details><summary>{}</summary><pre>",
                    escape_html(self.t(key))
                );
                let closing = "</pre></details>";
                overhead += opening.len() + closing.len();
                rendered.push((opening, escape_html(text), closing))
            }
            let mut budget = RICH_TEXT_LIMIT.saturating_sub(overhead);
            for (index, (opening, content, closing)) in rendered.iter().enumerate() {
                let remaining = rendered[index + 1..]
                    .iter()
                    .map(|(_, text, _)| text.len())
                    .sum::<usize>();
                let available = budget
                    .saturating_sub(remaining)
                    .max(budget / (rendered.len() - index));
                let mut content = content.clone();
                if content.len() > available {
                    content
                        .truncate(content.floor_char_boundary(available.saturating_sub("…".len())));
                    if let Some((head, tail)) = content.rsplit_once('&') {
                        if !tail.contains(';') {
                            content.truncate(head.len())
                        }
                    }
                    content.push('…')
                }
                markup.push_str(&format!("{opening}{content}{closing}"));
                budget = budget.saturating_sub(content.len())
            }
            markup.push_str(document);
            let page = json!({"html":markup,"media":[attachment("tool-record","document","attach://record")],"skip_entity_detection":true});
            match self
                .rich_upload(
                    page,
                    thread_id,
                    Value::Null,
                    Value::Null,
                    vec![Upload::new("record", &filename, report.clone())],
                )
                .await
            {
                Ok(_) => return Ok(()),
                Err(e) if e.rich_rejected() => self.record(
                    "debug",
                    "telegram.rich.tool_rejected",
                    e.description(),
                    json!({}),
                ),
                Err(e) => return Err(e.into()),
            }
        }
        let text = mirror::format_tool_result(Some(&call), &result, &*self.services.settings, &l);
        if let Some(id) = self
            ._bot_send(
                &text,
                Value::Null,
                SendOptions {
                    thread_id,
                    prefer_rich: false,
                    ..Default::default()
                },
            )
            .await?
        {
            self.send_document(report, &filename, thread_id, Some(id))
                .await?
        }
        Ok(())
    }
    async fn _send_archived_task(&self, task: ArchivedTask) -> Response<()> {
        let answer_only = self.answer_only();
        let summary = split_html_for_telegram(&task.standard_summary, MESSAGE_LIMIT).remove(0);
        let (message_id, rich) = self
            ._send_formatted_message(&summary, Some(&task.rich_summary), None, &[])
            .await?;
        if let Some(message_id) = message_id {
            let preview = self.new_preview(message_id, rich, Some(task.session_id));
            {
                let mut d = preview.data.lock();
                d.has_log = rich && task.rich_summary.splitn(4, "\n\n").count() > 2 && task.has_log;
                d.summary = Some(if rich { task.rich_summary } else { summary });
            }
            self.state
                .lock()
                .task_previews
                .insert(message_id, preview.clone());
            preview.refresh(String::new).await?;
        }
        if !answer_only {
            for (call, result) in task.tools {
                self._send_tool_message(ToolMessage {
                    call,
                    result,
                    thread_id: None,
                })
                .await?
            }
        }
        self._send_final(FinalAnswer {
            answer: task.answer,
            thread_id: None,
        })
        .await
    }
    pub fn send_answer(&self, answer: Answer) {
        let d = self.state.lock();
        if d.running && !d.stopping {
            d.queue(Outgoing::Answer(FinalAnswer {
                answer,
                thread_id: d.draft_thread,
            }))
        }
    }
    async fn _send_standard_answer(&self, item: &FinalAnswer) -> Response<()> {
        if let Some(text) = mirror::format_assistant(
            &item.answer.text,
            item.answer.cancelled,
            &*self.services.settings,
        ) {
            self._bot_send(
                &text,
                Value::Null,
                SendOptions {
                    thread_id: item.thread_id,
                    prefer_rich: false,
                    ..Default::default()
                },
            )
            .await?;
        }
        Ok(())
    }
    pub async fn _send_final(&self, item: FinalAnswer) -> Response<()> {
        if !self.rich_messages() {
            return self._send_standard_answer(&item).await;
        }
        let mut source = item.answer.text.clone();
        if item.answer.cancelled {
            source = format!(
                "<p><i>{}</i></p>\n\n{source}",
                self.t("tgm.rich_interrupted")
            )
        }
        if self.flag("telegram_assistant_header", false) {
            source = format!("<p><b>{}</b></p>\n\n{source}", self.t("tgm.assistant"))
        }
        let (pages, mut attachment) = rich_answer(&source, false);
        let mut sent = 0;
        for page in pages {
            match self
                ._send_rich_page(page, item.thread_id, Value::Null, Value::Null)
                .await
            {
                Ok(_) => sent += 1,
                Err(error) if error.rich_rejected() => {
                    self.record(
                        "debug",
                        "telegram.rich.rejected",
                        error.description(),
                        json!({}),
                    );
                    if matches!(error, Error::NotFound(_)) {
                        self.state.lock().rich_supported = false
                    }
                    if sent == 0 {
                        return self._send_standard_answer(&item).await;
                    }
                    attachment = true;
                    break;
                }
                Err(error) if unconfirmed(&error) => {
                    self.record(
                        "warning",
                        "telegram.rich.unconfirmed",
                        error.description(),
                        json!({"confirmed_pages":sent}),
                    );
                    return Ok(());
                }
                Err(error) => return Err(error.into()),
            }
        }
        if attachment {
            if sent == 0 {
                let excerpt = escape_html(item.answer.text.chars().take(1200).collect::<String>());
                self._send_rich_page(
                    json!({"html":format!("<p>{excerpt}…</p>")}),
                    item.thread_id,
                    Value::Null,
                    Value::Null,
                )
                .await?;
            }
            self.send_document(
                item.answer.text.into_bytes(),
                "answer.md",
                item.thread_id,
                None,
            )
            .await?
        }
        Ok(())
    }
}
impl TelegramBridge {
    fn preview(&self) -> Option<Arc<TelegramTaskPreview>> {
        let d = self.state.lock();
        d.task_previews.get(&d.task_status_message_id?).cloned()
    }
    pub fn has_task_preview(&self) -> bool {
        self.state.lock().task_status_message_id.is_some()
    }
    pub fn show_action(&self, action: &str, can_stop: bool) {
        let preview = self.preview();
        let same = preview.as_ref().and_then(|p| {
            let d = p.data.lock();
            (d.action == action)
                .then(|| html_escape::decode_html_entities(&d.stream_status).into_owned())
        });
        let status = same.unwrap_or_else(|| {
            if action == "compress_history" {
                return format!(
                    "{} {}",
                    mirror::tool_emoji(action, None),
                    self.t("tgm.tool_compress_history")
                );
            }
            let icon = match action {
                "read" => mirror::tool_emoji(action, None),
                "research" => "🔎",
                "testing" => "🧪",
                "waiting" => "⏳",
                "answer" => "📝",
                _ => "🛠️",
            };
            let action = if action == "read" { "research" } else { action };
            format!(
                "{icon} {}",
                self.t(&format!(
                    "tgm.action_{action}_{}",
                    rand::random_range(0..10)
                ))
            )
        });
        if let Some(p) = &preview {
            let mut d = p.data.lock();
            d.action = action.into();
            d.stream_status = escape_html(&status);
            p.changed.notify_one()
        }
        if self.is_silent_turn() {
            if let Some(preview) = preview.filter(|_| !self.silent_tool_dump()) {
                let mut d = preview.data.lock();
                if !d.stopped {
                    if !can_stop {
                        d.stop_action.clear()
                    } else if d.stop_action.is_empty() {
                        d.stop_action = format!("taskv:stop:{:016x}", rand::random::<u64>())
                    }
                    preview.changed.notify_one()
                }
            }
            return;
        }
        if preview.is_none()
            && self.rich_messages()
            && self.state.lock().draft_supported
            && self.flag("telegram_show_thinking", true)
        {
            self._queue_draft("", &status, can_stop)
        }
    }
    pub fn discard_draft(&self) {
        let draft = self.state.lock().draft.take();
        if let Some(draft) = draft {
            if let Some(refresh) = draft.lock().refresh.take() {
                refresh.abort()
            }
        }
    }
    fn _refresh_draft(&self, draft: Arc<Mutex<Draft>>) {
        let d = self.state.lock();
        if !d.draft.as_ref().is_some_and(|p| Arc::ptr_eq(p, &draft)) || d.send_queue.is_none() {
            return;
        }
        let mut frame = draft.lock();
        frame.refresh.take();
        if !frame.stopped && !frame.pending {
            frame.last_render = None;
            frame.pending = true;
            d.queue(Outgoing::Draft(draft.clone()))
        }
    }
    fn schedule_refresh(&self, draft: &Arc<Mutex<Draft>>, delay: Duration) {
        let d = self.state.lock();
        if !d.draft.as_ref().is_some_and(|p| Arc::ptr_eq(p, draft)) {
            return;
        }
        let mut frame = draft.lock();
        if frame.stopped {
            return;
        }
        if let Some(refresh) = frame.refresh.take() {
            refresh.abort()
        }
        let weak = self.downgrade();
        let draft = draft.clone();
        let task = tokio::spawn(async move {
            sleep(delay).await;
            if let Some(this) = weak.upgrade() {
                this._refresh_draft(draft)
            }
        });
        frame.refresh = Some(task.abort_handle())
    }
    pub fn _queue_draft(&self, text: &str, status: &str, can_stop: bool) {
        let mut d = self.state.lock();
        if !d.running || d.stopping || d.send_queue.is_none() || d.agent_busy && self.silent_mode()
        {
            return;
        }
        let generation = d.turn_generation;
        let draft = d
            .draft
            .get_or_insert_with(|| {
                Arc::new(Mutex::new(Draft {
                    id: rand::random_range(1..=i32::MAX as i64),
                    generation,
                    ..Default::default()
                }))
            })
            .clone();
        let mut frame = draft.lock();
        if frame.stopped {
            return;
        }
        frame.text = text.into();
        frame.status = status.into();
        frame.can_stop = can_stop;
        if !frame.pending {
            frame.pending = true;
            d.queue(Outgoing::Draft(draft.clone()))
        }
    }
    pub async fn _deliver_draft(&self, draft: Arc<Mutex<Draft>>) -> Response<()> {
        let (bot, body, rendered) = {
            let d = self.state.lock();
            let mut frame = draft.lock();
            frame.pending = false;
            if !d.draft.as_ref().is_some_and(|p| Arc::ptr_eq(p, &draft))
                || frame.stopped
                || !d.rich_supported
                || !d.draft_supported
                || d.stopping
                || d.agent_busy && self.silent_mode()
            {
                return Ok(());
            }
            let (Some(bot), Some(chat)) = (d.bot.clone(), d.chat_id) else {
                return Ok(());
            };
            let rendered = (frame.render(), frame.can_stop);
            if frame.last_render.as_ref() == Some(&rendered) {
                return Ok(());
            }
            let body = json!({"chat_id":chat,"message_thread_id":d.draft_thread,"draft_id":frame.id,"rich_message":rendered.0,"can_stop":rendered.1,"keep_on_stop":rendered.1});
            (bot, body, rendered)
        };
        let result = timeout(
            Duration::from_secs(5),
            bot.call("sendRichMessageDraft", body, vec![]),
        )
        .await
        .unwrap_or_else(|_| Err(Error::Network("Telegram draft timed out".into())));
        match result {
            Ok(_) => {
                {
                    let mut frame = draft.lock();
                    frame.visible = true;
                    frame.last_render = Some(rendered)
                }
                self.schedule_refresh(&draft, Duration::from_secs(20));
                self.stop_typing();
                sleep(SEND_INTERVAL).await
            }
            Err(error) if error.rich_rejected() => {
                let desc = error.description().to_lowercase();
                if matches!(error, Error::NotFound(_))
                    || desc.contains("private")
                    || desc.contains("method")
                {
                    self.state.lock().draft_supported = false
                }
                self.record(
                    "debug",
                    "telegram.draft.rejected",
                    error.description(),
                    json!({}),
                );
                let text = draft.lock().text.clone();
                let fallback = {
                    let d = self.state.lock();
                    !d.draft_supported
                        && !text.is_empty()
                        && d.draft.as_ref().is_some_and(|p| Arc::ptr_eq(p, &draft))
                };
                if fallback {
                    self.discard_draft();
                    self.stream_text(&text, "answer")
                }
            }
            Err(Error::RetryAfter { retry_after, .. }) => {
                self.schedule_refresh(&draft, retry_after)
            }
            Err(error) if unconfirmed(&error) => self.record(
                "debug",
                "telegram.draft.delayed",
                error.description(),
                json!({}),
            ),
            Err(error) => return Err(error.into()),
        }
        Ok(())
    }
    fn interrupt(&self) {
        if let Some(runtime) = &self.services.runtime {
            runtime.hard_stop()
        }
        let cancel = self.hooks.lock().cancel_active_turn.clone();
        if let Some(cancel) = cancel {
            cancel()
        }
    }
    async fn _stop_draft(&self, event: &Value) -> Response<()> {
        {
            let d = self.state.lock();
            let Some(draft) = &d.draft else { return Ok(()) };
            let mut frame = draft.lock();
            if frame.stopped
                || !frame.visible
                || !frame.can_stop
                || !d.agent_busy
                || frame.generation != d.turn_generation
                || event["chat"]["id"].as_i64() != d.chat_id
                || event["chat"]["type"] != "private"
                || thread(event) != d.draft_thread
                || event["draft_id"] != frame.id
            {
                return Ok(());
            }
            frame.stopped = true;
            if let Some(refresh) = frame.refresh.take() {
                refresh.abort()
            }
        }
        self.interrupt();
        Ok(())
    }
    pub fn stream_text(&self, text: &str, kind: &str) {
        let visible;
        let text = if kind == "answer" {
            visible = without_infographics(text);
            visible.as_ref()
        } else {
            text
        };
        if text.trim().is_empty() {
            return;
        }
        {
            let d = self.state.lock();
            if !d.running || d.stopping || d.send_queue.is_none() {
                return;
            }
        }
        if self.is_silent_turn() {
            if kind == "answer" && !self.silent_tool_dump() {
                if let Some(preview) = self.preview() {
                    let mut data = preview.data.lock();
                    if !data.stopped {
                        if data.stop_action.is_empty() {
                            data.stop_action = format!("taskv:stop:{:016x}", rand::random::<u64>());
                            preview.changed.notify_one()
                        }
                        drop(data);
                        self.state.lock().silent_partial = text.into();
                    }
                }
            }
            return;
        }
        if kind == "answer" && self.rich_messages() && self.state.lock().draft_supported {
            self._queue_draft(text, "", true);
            return;
        }
        let mut d = self.state.lock();
        if kind == "reasoning"
            && d.streams.contains_key("answer")
            && !d.streams.contains_key("reasoning")
        {
            return;
        }
        let thread_id = d.draft_thread;
        let state = d
            .streams
            .entry(kind.into())
            .or_insert_with(|| {
                Arc::new(Mutex::new(StreamState {
                    thread_id,
                    kind: kind.into(),
                    ..Default::default()
                }))
            })
            .clone();
        let mut frame = state.lock();
        frame.text = text.into();
        if !frame.pending {
            frame.pending = true;
            d.queue(Outgoing::Stream(state.clone(), String::new(), kind.into()))
        }
    }
    pub fn show_request_retry(&self, attempt: i64, total: i64) {
        self.finish_request_notice(
            Some(self.translate("tgm.model_retry", json!({"attempt":attempt,"total":total}))),
            false,
        );
        self.state.lock().task_status_data.retrying = true
    }
    pub fn finish_request_notice(&self, text: Option<String>, terminal: bool) {
        {
            let mut d = self.state.lock();
            let data = &mut d.task_status_data;
            data.retrying = false;
            if terminal {
                data.failure = text;
                data.notice = None
            } else if data.notice == text {
                return;
            } else {
                data.notice = text
            }
        }
        if let Some(preview) = self.preview() {
            preview.changed.notify_one()
        }
    }
    pub fn report_turn_failure(&self, error: &str) {
        let retrying = self.state.lock().task_status_data.retrying;
        self.finish_request_notice(
            Some(mirror::format_turn_failure(
                Failure::from(error),
                &self.localization(),
                retrying,
            )),
            true,
        )
    }
    pub fn report_queue_failure(&self, error: &str) {
        self.send(
            escape_html(mirror::format_turn_failure(
                Failure::from(error),
                &self.localization(),
                false,
            )),
            true,
        )
    }
    pub fn discard_stream(&self) {
        self.discard_draft();
        {
            let mut d = self.state.lock();
            d.silent_partial.clear();
            for state in d.streams.values() {
                state.lock().text.clear()
            }
        }
        if let Some(preview) = self.preview() {
            preview.clear_stream_status()
        }
        self._finish_legacy(None, None);
    }
    pub fn finish_stream(
        &self,
        mut text: Option<Answer>,
        reasoning: Option<String>,
        is_final: bool,
    ) {
        let draft = self.state.lock().draft.clone();
        self.discard_draft();
        if let Some(draft) = draft {
            let frame = draft.lock();
            if frame.stopped {
                text = Some(Answer {
                    text: text
                        .filter(|a| !a.text.is_empty())
                        .map_or_else(|| frame.text.clone(), |a| a.text),
                    cancelled: true,
                })
            }
        }
        let preview = self.preview();
        if let Some(preview) = &preview {
            if preview.data.lock().stopped
                || text
                    .as_ref()
                    .is_some_and(|a| a.cancelled && a.text.is_empty())
            {
                text = Some(Answer {
                    text: text
                        .filter(|a| !a.text.is_empty())
                        .map_or_else(|| self.state.lock().silent_partial.clone(), |a| a.text),
                    cancelled: true,
                })
            }
            preview.clear_stream_status()
        }
        self.state.lock().silent_partial.clear();
        if let Some(answer) =
            text.take_if(|_| is_final && (self.is_silent_turn() || preview.is_some()))
        {
            self._finish_legacy(None, reasoning);
            let mut d = self.state.lock();
            d.buffered_answer = Some(FinalAnswer {
                answer,
                thread_id: d.draft_thread,
            });
            return;
        }
        if self.rich_messages() {
            let has_streams = !self.state.lock().streams.is_empty();
            if has_streams {
                self._finish_legacy(None, reasoning);
            } else if let Some(reasoning) = reasoning {
                self.send(reasoning, false)
            }
            if let Some(answer) = text {
                self.send_answer(answer)
            }
            return;
        }
        let legacy = text
            .and_then(|a| mirror::format_assistant(&a.text, a.cancelled, &*self.services.settings));
        if !self._finish_legacy(legacy.clone(), reasoning) {
            if let Some(text) = legacy {
                self.send(text, false)
            }
        }
    }
    pub fn finish_reasoning(&self, text: String) {
        let mut d = self.state.lock();
        let state = d.streams.remove("reasoning");
        if d.stopping || d.send_queue.is_none() {
            return;
        }
        if let Some(state) = state {
            d.queue(Outgoing::Stream(state, text, "final".into()))
        } else {
            drop(d);
            self.send(text, false)
        }
    }
    fn _finish_legacy(&self, text: Option<String>, reasoning: Option<String>) -> bool {
        let mut d = self.state.lock();
        let thinking = d.streams.remove("reasoning");
        let answer = d.streams.remove("answer");
        if d.stopping || d.send_queue.is_none() {
            return false;
        }
        if let Some(thinking) = thinking {
            d.queue(Outgoing::Stream(
                thinking,
                reasoning.unwrap_or_default(),
                "final".into(),
            ))
        } else if let Some(reasoning) = reasoning {
            if let Some(answer) = answer {
                d.queue(Outgoing::Stream(answer, reasoning, "final".into()));
                return false;
            }
            drop(d);
            self.send(reasoning, false);
            return false;
        }
        if let Some(answer) = answer {
            d.queue(Outgoing::Stream(
                answer,
                text.unwrap_or_default(),
                "final".into(),
            ));
            true
        } else {
            false
        }
    }
    async fn _deliver_stream(
        &self,
        state: Arc<Mutex<StreamState>>,
        mut text: String,
        kind: String,
    ) -> Response<()> {
        let (message_id, thread_id) = {
            let mut frame = state.lock();
            if kind != "final" {
                frame.pending = false;
                text = if kind == "reasoning" {
                    mirror::format_reasoning(&frame.text, &self.localization()).unwrap_or_default()
                } else {
                    escape_html(&frame.text)
                };
                text = split_html_for_telegram(&text, MESSAGE_LIMIT).remove(0)
            }
            (frame.message_id, frame.thread_id)
        };
        if let Some(message_id) = message_id {
            if kind != "final" {
                self.edit_message_text_by_id(message_id, &text, Value::Null, true)
                    .await;
                sleep(SEND_INTERVAL).await
            } else if !text.is_empty() {
                self.replace_in_thread(message_id, &text, thread_id).await
            } else if let Some(bot) = self.bot() {
                if let Err(error) = bot
                    .call(
                        "deleteMessage",
                        json!({"chat_id":self.chat_id(),"message_id":message_id}),
                        vec![],
                    )
                    .await
                {
                    self.record(
                        "warning",
                        "telegram.stream.delete_failed",
                        "Telegram preview deletion failed",
                        json!({"exception":error.to_string()}),
                    )
                }
            }
        } else if !text.is_empty() {
            let id = self
                ._bot_send(
                    &text,
                    Value::Null,
                    SendOptions {
                        thread_id,
                        ..Default::default()
                    },
                )
                .await?;
            state.lock().message_id = id;
        }
        Ok(())
    }
}
impl TelegramBridge {
    pub fn begin_turn(&self) -> Response<()> {
        self.discard_draft();
        if let Some(preview) = self.preview() {
            preview.clear_stream_status()
        }
        let thread = if let Some(topics) = self.topics() {
            let id = self.services.session()?.lock().id.clone();
            let thread = topics.find(&id)?.filter(|t| *t != 0);
            topics.set_thread(thread.unwrap_or_default());
            thread
        } else {
            self.state.lock().next_thread
        };
        let mut d = self.state.lock();
        d.silent_partial.clear();
        d.draft_thread = thread;
        d.next_thread = None;
        d.turn_generation += 1;
        d.agent_busy = true;
        Ok(())
    }
    pub async fn begin_terminal_turn(
        &self,
        session: &SharedSession,
        preview: &str,
    ) -> Response<()> {
        if let Some(topics) = self.topics() {
            let (id, mut title) = {
                let s = session.lock();
                (
                    s.id.clone(),
                    if s.title.is_empty() {
                        preview
                    } else {
                        &s.title
                    }
                    .trim()
                    .to_string(),
                )
            };
            if title.is_empty() {
                title = self.t("tgm.topic_new")
            }
            if let Err(error) = topics.ensure_thread(&title, &id).await {
                self.record(
                    "warning",
                    "telegram.topic.create_failed",
                    "Не удалось создать тему",
                    json!({"session_id":id,"exception":error}),
                )
            }
        }
        self.begin_turn()
    }
    fn _task_provider_status(&self, model: &ModelSelection, refresh: bool) -> String {
        let Some(providers) = &self.services.providers else {
            return String::new();
        };
        let session = self.state.lock().task_status_session.clone();
        let route = self
            .projection
            .as_ref()
            .map(|p| {
                p.lock()
                    .routed_provider(session.as_ref(), &model.model_id)
                    .to_string()
            })
            .unwrap_or_default();
        let provider = providers.get_provider(&model.provider_id);
        mirror::format_provider_status(
            providers,
            provider.as_ref(),
            model,
            &self.localization(),
            &route,
            false,
            refresh,
        )
        .unwrap_or_default()
    }
    pub async fn begin_user_task(
        &self,
        text: &str,
        session: SharedSession,
        message_id: &str,
        model: ModelSelection,
    ) -> Response<()> {
        self.begin_task_status(
            &mirror::task_status_header(text),
            Some(model),
            Some(session.clone()),
        )
        .await?;
        let directory = self.services.sessions()?.location(&session.lock(), false)?;
        self.state.lock().task_preview_paths = Some((
            task_preview_path(&directory, message_id, false),
            task_preview_path(&directory, message_id, true),
        ));
        Ok(())
    }
    fn new_preview(
        &self,
        message_id: i64,
        rich: bool,
        session_id: Option<String>,
    ) -> Arc<TelegramTaskPreview> {
        let weak = self.downgrade();
        let edit: super::task_preview::Edit = Arc::new(move |id, text, rows, rich| {
            let weak = weak.clone();
            Box::pin(async move {
                let Some(this) = weak.upgrade() else {
                    return Ok(false);
                };
                Ok(this._edit_task_card(id, &text, &rows, rich).await)
            })
        });
        Arc::new(TelegramTaskPreview::new(
            message_id,
            self.services.settings.clone(),
            edit,
            rich,
            session_id,
        ))
    }
    pub async fn begin_task_status(
        &self,
        text: &str,
        model: Option<ModelSelection>,
        session: Option<SharedSession>,
    ) -> Response<()> {
        self._finish_task_preview().await;
        let previews = self.state.lock().task_previews.clone();
        let finished = previews
            .iter()
            .filter_map(|(&id, p)| {
                let d = p.data.lock();
                (!d.running() && d.selection.is_none() && !d.showing_plan).then_some(id)
            })
            .collect::<Vec<_>>();
        let mut text = text.to_string();
        let thread = {
            let mut d = self.state.lock();
            for id in finished.iter().take(finished.len().saturating_sub(20)) {
                d.task_previews.shift_remove(id);
            }
            d.task_preview_paths = None;
            d.task_status_text = text.clone();
            d.task_status_model = model.clone();
            d.task_status_session = session.clone();
            d.task_status_data = Default::default();
            d.draft_thread
        };
        if let Some(model) = model {
            let status = self._task_provider_status(&model, true);
            if !status.is_empty() {
                text.push('\n');
                text.push_str(&status)
            }
        }
        let (id, rich) = self
            ._send_formatted_message(&text, None, thread, &[])
            .await?;
        self.state.lock().task_status_message_id = id;
        if let Some(message_id) = id {
            let preview = self.new_preview(message_id, rich, session.map(|s| s.lock().id.clone()));
            self.state
                .lock()
                .task_previews
                .insert(message_id, preview.clone());
            preview.changed.notify_one();
            self.pin_message_by_id(message_id).await;
            let this = self.clone();
            let mut d = self.state.lock();
            let task = tokio::spawn(super::topics::inherit(async move {
                if let Err(error) = this._run_task_status_updates(preview).await {
                    this.record(
                        "debug",
                        "telegram.task_preview.refresh_failed",
                        &error,
                        json!({"message_id":message_id,"exception":error}),
                    )
                }
                this.state.lock().task_preview_updates.remove(&message_id);
            }));
            d.task_preview_updates.insert(message_id, task);
        }
        Ok(())
    }
    pub fn update_task_status(&self, request: bool, input: i64, cache: i64, output: i64) {
        let mut d = self.state.lock();
        let data = &mut d.task_status_data;
        data.requests += i64::from(request);
        data.input_tokens += input;
        data.cache_tokens += cache;
        data.output_tokens += output
    }
    pub fn record_agent_message(&self, text: &str) {
        let visible = without_infographics(text);
        let text = visible.trim();
        if text.is_empty() {
            return;
        }
        {
            let mut d = self.state.lock();
            let data = &mut d.task_status_data;
            data.agent_messages
                .entry(data.history.len())
                .or_default()
                .push(text.into())
        }
        if let Some(preview) = self.preview() {
            let mut d = preview.data.lock();
            d.has_log = preview.rich;
            d.showing_log = true;
            preview.changed.notify_one()
        }
    }
    pub fn record_tool_result(&self, call: Option<&ToolCall>, result: &ToolResult) {
        let text = mirror::task_tool_entry(call, result, Some(&self.localization()));
        self.state.lock().task_status_data.history.push(text);
        if let Some(preview) = self.preview().filter(|preview| preview.rich) {
            let mut d = preview.data.lock();
            if !d.has_log {
                d.has_log = true;
                preview.changed.notify_one()
            }
        }
    }
    pub fn _task_status_summary(&self, rich: bool) -> String {
        let (header, model, data) = {
            let d = self.state.lock();
            (
                d.task_status_text.clone(),
                d.task_status_model.clone(),
                d.task_status_data.clone(),
            )
        };
        let status = model
            .map(|m| self._task_provider_status(&m, false))
            .unwrap_or_default();
        let summary = mirror::format_task_status(
            &header,
            data.requests,
            data.history.len() as i64,
            data.input_tokens,
            data.cache_tokens,
            data.output_tokens,
            &data.history,
            &self.localization(),
            &status,
            0,
            rich,
            0,
            Some(&data.agent_messages),
        );
        let footer = data
            .failure
            .or(data.notice)
            .map(|text| format!("\n\n{}", escape_html(self.fit(&text, 500))))
            .unwrap_or_default();
        if rich {
            return format!("{summary}{footer}");
        }
        let summary = split_html_for_telegram(
            &summary,
            MESSAGE_LIMIT.saturating_sub(footer.encode_utf16().count()),
        )
        .remove(0);
        format!("{}{footer}", summary.trim_end())
    }
    pub fn show_task_plan(&self, plan: &Plan) {
        let Some(preview) = self.preview().filter(|p| p.rich) else {
            if !plan.steps.is_empty() {
                self.send(mirror::format_plan(plan, &self.localization()), false)
            }
            return;
        };
        let mut d = preview.data.lock();
        if plan.steps.is_empty() {
            d.plan.clear();
            d.showing_plan = false
        } else {
            d.plan = mirror::format_plan(plan, &self.localization())
        }
        preview.changed.notify_one()
    }
    pub fn show_subagent_run(&self, run: &str, tracker: Tracker) {
        if let Some(preview) = self.preview() {
            let entry_id = preview.add(SubagentView::new(self.services.settings.clone(), tracker));
            self.state
                .lock()
                .task_preview_runs
                .insert(run.into(), (preview, entry_id));
        }
    }
    pub fn finish_subagent_run(&self, run: &str) {
        let linked = self.state.lock().task_preview_runs.remove(run);
        if let Some((preview, entry_id)) = linked {
            let _ = preview.finish_entry(entry_id);
        }
    }
    pub fn show_background_job(&self, event: &BackgroundJobEvent) {
        if !self.is_running() {
            return;
        }
        let job = event.job.clone();
        if event.kind == "started" {
            if let (Some(preview), Some(processes)) = (self.preview(), self.processes.clone()) {
                let id = job.id.clone();
                let entry_id = preview.add(BackgroundJobView::new(
                    self.services.settings.clone(),
                    processes,
                    job,
                ));
                self.state
                    .lock()
                    .task_preview_jobs
                    .insert(id, (preview, entry_id));
            }
            return;
        }
        let linked = self.state.lock().task_preview_jobs.remove(&job.id);
        if let Some((preview, entry_id)) = linked {
            {
                let mut d = preview.data.lock();
                if d.selection == Some(entry_id) {
                    if let Some(Entry::Background(view)) = d.entries.get_mut(&entry_id) {
                        view.finish(job)
                    }
                }
            }
            let _ = preview.finish_entry(entry_id);
        }
    }
    pub async fn export_session(&self, session_id: Option<&str>) -> Response<()> {
        let mut session = self.services.runtime()?.session();
        let mut session_id = session_id.map(str::to_string);
        if let Some(topics) = self.topics().filter(|_| session_id.is_none()) {
            session_id = topics
                .bindings()?
                .get(&topics.thread())
                .map(|b| b.0.clone());
            if session_id.is_none() {
                self.say(&self.t("tgm.export_empty")).await;
                return Ok(());
            }
        }
        if let Some(id) =
            session_id.filter(|id| session.as_ref().is_none_or(|s| s.lock().id != *id))
        {
            session = self
                .services
                .sessions()?
                .load(&id)?
                .map(|s| Arc::new(Mutex::new(s)))
        }
        let Some(session) = session.filter(|s| s.lock().message_count() != 0) else {
            self.say(&self.t("tgm.export_empty")).await;
            return Ok(());
        };
        let (markdown, id) = {
            let s = session.lock();
            (
                build_export_markdown(&s, &self.localization().get_lang())?,
                s.id.clone(),
            )
        };
        self.send_document(markdown.into_bytes(), &format!("{id}.md"), None, None)
            .await
    }
    pub async fn navigate_task_preview(&self, data: &str, cb: &Value) -> Response<()> {
        let message_id = id(&cb["message"]);
        let preview = {
            let d = self.state.lock();
            d.chat_id
                .filter(|id| cb["message"]["chat"]["id"] == *id && user(cb)["id"] == *id)
                .and_then(|_| d.task_previews.get(&message_id).cloned())
        };
        if data == "taskv:export" {
            if let Some(id) = preview.as_ref().and_then(|p| p.session_id.as_deref()) {
                self.answer_callback(cb, "", false).await;
                return self.export_session(Some(id)).await;
            }
        }
        if data.starts_with("taskv:stop:") {
            let active = {
                let d = self.state.lock();
                d.agent_busy && d.task_status_message_id == Some(message_id)
            };
            let valid = preview.as_ref().is_some_and(|p| {
                let mut d = p.data.lock();
                if !active || d.stop_action != data {
                    return false;
                }
                d.stopped = true;
                d.stop_action.clear();
                p.changed.notify_one();
                true
            });
            if !valid {
                self.answer_callback(cb, &self.t("tgm.stale_menu"), false)
                    .await;
                return Ok(());
            }
            self.interrupt();
            self.answer_callback(cb, "", false).await;
            return Ok(());
        }
        let Some(preview) =
            preview.filter(|p| p.navigate(data.strip_prefix("taskv:").unwrap_or(data)))
        else {
            self.answer_callback(cb, &self.t("tgm.stale_menu"), false)
                .await;
            return Ok(());
        };
        self.answer_callback(cb, "", false).await;
        preview
            .refresh(|| self._task_status_summary(preview.rich))
            .await?;
        self.drop_closed(&preview);
        Ok(())
    }
    fn drop_closed(&self, preview: &TelegramTaskPreview) {
        if preview.closed() {
            let mut d = self.state.lock();
            if d.task_status_message_id != Some(preview.message_id) {
                d.task_previews.shift_remove(&preview.message_id);
            }
        }
    }
    async fn _run_task_status_updates(&self, preview: Arc<TelegramTaskPreview>) -> Response<()> {
        loop {
            if preview.running() {
                let _ = timeout(Duration::from_secs(2), preview.changed.notified()).await;
            }
            preview
                .refresh(|| self._task_status_summary(preview.rich))
                .await?;
            if !preview.running() {
                preview
                    .refresh(|| self._task_status_summary(preview.rich))
                    .await?;
                break;
            }
        }
        self.drop_closed(&preview);
        Ok(())
    }
    async fn _finish_task_preview(&self) {
        let preview = self.preview();
        self.finish_request_notice(None, false);
        let paths = self.state.lock().task_preview_paths.take();
        let mut saved = None;
        if let Some((standard, rich)) = paths {
            for (rich, path) in [(false, standard), (true, rich)] {
                let summary = self._task_status_summary(rich);
                if let Err(error) = std::fs::create_dir_all(path.parent().unwrap())
                    .and_then(|_| std::fs::write(&path, &summary))
                {
                    self.record(
                        "warning",
                        "telegram.task_preview.save_failed",
                        "Could not save Telegram task preview",
                        json!({"exception":error.to_string()}),
                    )
                }
                if preview.as_ref().is_some_and(|p| p.rich == rich) {
                    saved = Some(summary)
                }
            }
        }
        if let Some(preview) = preview {
            let summary = saved.unwrap_or_else(|| self._task_status_summary(preview.rich));
            preview.data.lock().summary = Some(summary);
            preview.changed.notify_one();
            let updater = if !preview.running() {
                self.state
                    .lock()
                    .task_preview_updates
                    .remove(&preview.message_id)
            } else {
                None
            };
            if let Some(task) = updater {
                let _ = task.await;
            } else {
                let _ = preview
                    .refresh(|| self._task_status_summary(preview.rich))
                    .await;
            }
            if preview.closed() {
                self.state
                    .lock()
                    .task_previews
                    .shift_remove(&preview.message_id);
            }
        }
        self.state.lock().task_status_message_id = None;
    }
    pub async fn end_turn(&self, waiting: bool) {
        if waiting {
            self.show_action("waiting", false);
            if self.state.lock().buffered_answer.is_some() {
                self._flush_silent_buffer()
            }
            return;
        }
        let preview = self.preview();
        let draft = self.state.lock().draft.clone();
        if draft.is_some_and(|d| d.lock().stopped)
            || preview.as_ref().is_some_and(|p| p.data.lock().stopped)
        {
            self.finish_stream(None, None, true)
        }
        if let Some(preview) = preview {
            preview.clear_stream_status()
        }
        self.state.lock().silent_partial.clear();
        self._finish_task_preview().await;
        {
            let mut d = self.state.lock();
            d.task_status_model = None;
            d.task_status_session = None;
            d.task_status_data = Default::default();
            d.streams.clear()
        }
        self.discard_draft();
        {
            let mut d = self.state.lock();
            d.draft_thread = None;
            d.agent_busy = false
        }
        self._flush_silent_buffer()
    }
}

#[cfg(test)]
mod transport_parity_tests {
    use super::*;
    #[test]
    fn socks_routes_keep_remote_dns_and_http_urls_are_unchanged() {
        for scheme in ["socks", "socks5", "socks5h", "SOCKS5"] {
            assert_eq!(
                NativeBot::proxy_url(&format!("{scheme}://localhost:1080")),
                "socks5h://localhost:1080"
            );
        }
        for scheme in ["socks4", "socks4a"] {
            assert_eq!(
                NativeBot::proxy_url(&format!("{scheme}://localhost:1080")),
                "socks4a://localhost:1080"
            );
        }
        assert_eq!(
            NativeBot::proxy_url("http://localhost:1080"),
            "http://localhost:1080"
        );
    }

    #[test]
    fn explicit_bad_tls_bundle_is_not_silently_replaced_by_defaults() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("roots.pem");
        assert_eq!(
            NativeBot::tls_roots(Some(&path)).err().unwrap(),
            "Could not read the configured Telegram TLS certificates"
        );
        std::fs::write(&path, "not a PEM object").unwrap();
        assert_eq!(
            NativeBot::tls_roots(Some(&path)).err().unwrap(),
            "The Telegram TLS certificate bundle contains no certificates"
        );
    }
}
