use super::definitions::contracts::CommandUi;
use crate::{
    application::{
        autoprune_policy::AutoprunePolicy,
        frontend::{contracts::FrontendAgentRun, maintenance::FrontendMaintenanceService},
        providers::service::ProviderService,
    },
    core::{
        model_mapper::truthy,
        models::constants::DEFAULT_CONTEXT_LIMIT,
        ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    },
};
use futures::future::{AbortHandle, Abortable};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    future::Future,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
};
use tokio::task::JoinHandle;

pub struct Busy<'a>(&'a dyn CommandUi);
impl Drop for Busy<'_> {
    fn drop(&mut self) {
        self.0.dynamic_line("busy", None);
    }
}
pub fn busy(ui: &dyn CommandUi, label: String) -> Busy<'_> {
    ui.dynamic_line("busy", Some(label));
    Busy(ui)
}

pub const COMPRESSION_COMMAND: &str = "\0compress_finished";
pub struct PendingCompression {
    pub session_id: String,
    pub rounds: i64,
    pub tail_index: i64,
    pub history: String,
    pub summary: String,
    pub model: String,
}
#[derive(Default)]
struct Tasks {
    recap: Option<JoinHandle<Result<String, String>>>,
    deliveries: Vec<JoinHandle<()>>,
    compression: Option<JoinHandle<()>>,
    automatic_epoch: u64,
    cancelled_epoch: Option<u64>,
    manual: Option<(u64, AbortHandle)>,
    pending: Option<PendingCompression>,
    scheduled_round: i64,
    last_compression: Option<i64>,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum CompressionInterrupt {
    Confirm,
    Cancelled,
    Consumed,
}

impl Tasks {
    fn active_compression_epoch(&self) -> Option<u64> {
        self.manual.as_ref().map(|(epoch, _)| *epoch).or_else(|| {
            self.compression
                .as_ref()
                .filter(|task| !task.is_finished())
                .map(|_| self.automatic_epoch)
        })
    }

    fn cancel_compression(&mut self, epoch: u64) {
        if self.cancelled_epoch == Some(epoch) {
            return;
        }
        self.cancelled_epoch = Some(epoch);
        if let Some((_, abort)) = &self.manual {
            abort.abort();
        } else if let Some(task) = &self.compression {
            task.abort();
            self.scheduled_round = 0;
        }
    }
}
#[derive(Default, Clone)]
pub struct MaintenanceTasks {
    tasks: Arc<Mutex<Tasks>>,
    compression_epoch: Arc<AtomicU64>,
}
impl MaintenanceTasks {
    pub fn maybe_launch_recap(
        &self,
        run: &dyn FrontendAgentRun,
        service: &FrontendMaintenanceService,
        message_number: i64,
        diagnostics: Arc<dyn DiagnosticSink>,
    ) {
        if message_number <= 0 || message_number % 10 != 0 {
            return;
        }
        let Some(session) = run.session() else {
            return;
        };
        let mut session = session.lock();
        let text = match service.recap_source(&mut session) {
            Ok(text) if !text.trim().is_empty() => text,
            Ok(_) => return,
            Err(error) => {
                diagnostics.record(
                    "debug",
                    "terminal.recap_source_failed",
                    "Recap source failed",
                    json!({"error":error}).as_object().unwrap(),
                );
                return;
            }
        };
        if let Some(prior) = self.tasks.lock().recap.replace(tokio::spawn({
            let service = service.clone();
            async move { service.generate_recap(&text).await }
        })) {
            prior.abort();
        }
        diagnostics.record(
            "info",
            "terminal.recap_launched",
            "Recap generation launched",
            json!({"message_number":message_number,"session_id":session.id})
                .as_object()
                .unwrap(),
        );
    }
    pub fn schedule_recap_output(
        &self,
        settings: Arc<dyn SettingsPort>,
        diagnostics: Arc<dyn DiagnosticSink>,
        output: impl FnOnce(Result<String, String>) + Send + 'static,
    ) {
        let mut tasks = self.tasks.lock();
        let Some(task) = tasks.recap.take() else {
            return;
        };
        tasks.deliveries.retain(|handle| !handle.is_finished());
        tasks.deliveries.push(tokio::spawn(async move {
            struct CancelOnDrop(Option<JoinHandle<Result<String, String>>>);
            impl Drop for CancelOnDrop {
                fn drop(&mut self) {
                    if let Some(task) = self.0.take() {
                        task.abort();
                    }
                }
            }
            let mut generation = CancelOnDrop(Some(task));
            match generation.0.as_mut().unwrap().await {
                Ok(Ok(text)) if !text.trim().is_empty() => {
                    let icon = settings.get("menu_icons.plan", "".into());
                    output(Ok(format!(
                        "{} {}\n\n",
                        icon.as_str().unwrap_or(""),
                        text.trim()
                    )));
                }
                Ok(Err(error)) => diagnostics.record(
                    "debug",
                    "terminal.recap_generation_failed",
                    "Recap generation failed",
                    json!({"error":error}).as_object().unwrap(),
                ),
                Err(error) if !error.is_cancelled() => output(Err(error.to_string())),
                _ => (),
            }
        }));
    }
    pub async fn close(&self) {
        let mut old = {
            let mut lock = self.tasks.lock();
            std::mem::take(&mut *lock)
        };
        if let Some(task) = old.recap.take() {
            task.abort();
            let _ = task.await;
        }
        if let Some((_, abort)) = old.manual.take() {
            abort.abort();
        }
        if let Some(task) = old.compression.take() {
            task.abort();
            let _ = task.await;
        }
        for task in &old.deliveries {
            task.abort();
        }
        for task in old.deliveries {
            let _ = task.await;
        }
    }
    pub fn is_compressing(&self) -> bool {
        self.active_compression_epoch().is_some()
    }
    /// Identify the active attempt, so a confirmation never applies to a
    /// later generation or a different compression.
    pub fn active_compression_epoch(&self) -> Option<u64> {
        self.tasks.lock().active_compression_epoch()
    }
    pub fn cancel_compression(&self) -> bool {
        let mut tasks = self.tasks.lock();
        let Some(epoch) = tasks.active_compression_epoch() else {
            return false;
        };
        tasks.cancel_compression(epoch);
        true
    }
    /// Dispatch Ctrl+C to the compressor before considering the active
    /// agent. Consume a second cancellation while its cleanup is pending.
    pub fn compression_interrupt(
        &self,
        confirmed: &mut Option<u64>,
    ) -> Option<CompressionInterrupt> {
        let mut tasks = self.tasks.lock();
        let epoch = tasks.active_compression_epoch()?;
        let action = if tasks.cancelled_epoch == Some(epoch) {
            CompressionInterrupt::Consumed
        } else if *confirmed == Some(epoch) {
            tasks.cancel_compression(epoch);
            CompressionInterrupt::Cancelled
        } else {
            *confirmed = Some(epoch);
            CompressionInterrupt::Confirm
        };
        Some(action)
    }
    /// Keep the manual generator independently cancellable without changing
    /// the active agent turn or retrying an explicitly cancelled request.
    pub async fn run_manual_compression<T>(
        &self,
        generation: impl Future<Output = T>,
    ) -> Option<T> {
        struct ClearManual<'a>(&'a MaintenanceTasks, u64);
        impl Drop for ClearManual<'_> {
            fn drop(&mut self) {
                let mut tasks = self.0.tasks.lock();
                if tasks
                    .manual
                    .as_ref()
                    .is_some_and(|(epoch, _)| *epoch == self.1)
                {
                    tasks.manual = None;
                }
            }
        }
        let epoch = self.compression_epoch.fetch_add(1, Ordering::Relaxed);
        let (abort, registration) = AbortHandle::new_pair();
        if let Some((_, previous)) = self.tasks.lock().manual.replace((epoch, abort)) {
            previous.abort();
        }
        let _clear = ClearManual(self, epoch);
        Abortable::new(generation, registration).await.ok()
    }
    #[allow(clippy::too_many_arguments)]
    pub fn maybe_auto_compress(
        &self,
        run: &dyn FrontendAgentRun,
        service: FrontendMaintenanceService,
        providers: &ProviderService,
        settings: Arc<dyn SettingsPort>,
        diagnostics: Arc<dyn DiagnosticSink>,
        ui: Arc<dyn CommandUi>,
        ready: Arc<dyn Fn() + Send + Sync>,
    ) -> Result<(), String> {
        let capabilities = match run.conversation().try_capabilities() {
            Ok(capabilities) => capabilities,
            Err(error) => {
                let error = crate::application::model_invocation::InvocationError::from(error);
                diagnostics.record(
                    "debug",
                    "terminal.prune_profile_failed",
                    "Compression profile resolution failed",
                    json!({"error": error.message, "error_type": error.kind})
                        .as_object()
                        .unwrap(),
                );
                return Ok(());
            }
        };
        self.maybe_auto_compress_with_capabilities(
            run,
            service,
            providers,
            settings,
            diagnostics,
            ui,
            ready,
            &capabilities,
        )
    }

    #[allow(clippy::too_many_arguments)]
    pub fn maybe_auto_compress_with_capabilities(
        &self,
        run: &dyn FrontendAgentRun,
        service: FrontendMaintenanceService,
        providers: &ProviderService,
        settings: Arc<dyn SettingsPort>,
        diagnostics: Arc<dyn DiagnosticSink>,
        ui: Arc<dyn CommandUi>,
        ready: Arc<dyn Fn() + Send + Sync>,
        capabilities: &crate::core::models::providers::ModelCapabilities,
    ) -> Result<(), String> {
        let policy = AutoprunePolicy::new(settings.clone());
        let Some(profile) = autoprune_profile(&policy, capabilities)? else {
            return Ok(());
        };
        let sample = |key: &str, default: i64| {
            policy
                .profile_get(&profile, key, default.into())
                .map(|value| value.as_i64().unwrap_or(default))
        };
        let every = sample("autoprune_compress_every_rounds", 10)?;
        let at_tokens = sample("autoprune_compress_at_tokens", 200_000)?;
        let safety = sample("autoprune_safety_percent", 90)?;
        let selection = run.model();
        let max = if selection.provider_id.is_empty() || selection.model_id.is_empty() {
            context_window(providers, settings.as_ref())
        } else {
            model_window(providers, &selection.provider_id, &selection.model_id)
        };
        let Some(session) = run.session() else {
            return Ok(());
        };
        let mut session = session.lock();
        let rounds = session.message_count();
        let context = session.context_tokens()?;
        let mut tasks = self.tasks.lock();
        let base = tasks
            .last_compression
            .unwrap_or_else(|| session.compression_round_count());
        if rounds == tasks.scheduled_round
            || tasks.pending.is_some()
            || tasks
                .compression
                .as_ref()
                .is_some_and(|task| !task.is_finished())
        {
            return Ok(());
        }
        let round_hit = rounds - base >= every;
        let token_hit = context >= at_tokens;
        let percent_hit = (context as f64 / max as f64) >= safety as f64 / 100.;
        if !round_hit && !token_hit && !percent_hit {
            return Ok(());
        }
        let mut tail = session.tail_split_index(4)? as i64;
        if tail <= 0 {
            tail = session.messages.len() as i64;
        }
        if tail <= 0 {
            return Ok(());
        }
        let history = service.compression_source(&mut session, tail)?;
        if history.trim().is_empty() {
            return Ok(());
        }
        let session_id = session.id.clone();
        let state = Arc::downgrade(&self.tasks);
        tasks.scheduled_round = rounds;
        diagnostics.record("info","terminal.auto_compress_trigger","Automatic compression triggered",
            json!({"session_id":session_id,"rounds":rounds,"context_tokens":context,"hit_rounds":round_hit,"hit_tokens":token_hit,"hit_percent":percent_hit}).as_object().unwrap());
        let epoch = self.compression_epoch.fetch_add(1, Ordering::Relaxed);
        tasks.automatic_epoch = epoch;
        tasks.compression = Some(tokio::spawn(async move {
            for attempt in 1..=3 {
                let local = crate::localization::Localization::new(settings.as_ref());
                let label = local
                    .t("sh.compressing", &Default::default())
                    .unwrap_or_else(|_| "Compressing".into());
                let result = {
                    let _busy = busy(ui.as_ref(), format!("{label} ({attempt}/3)"));
                    service.generate_compression(&history, "autoprune").await
                };
                match result {
                    Ok((summary, model)) if !summary.trim().is_empty() => {
                        let Some(state) = state.upgrade() else {
                            return;
                        };
                        {
                            let mut tasks = state.lock();
                            if tasks.automatic_epoch != epoch
                                || tasks.cancelled_epoch == Some(epoch)
                            {
                                return;
                            }
                            tasks.pending = Some(PendingCompression {
                                session_id,
                                rounds,
                                tail_index: tail,
                                history,
                                summary: summary.trim().into(),
                                model,
                            });
                        }
                        ready();
                        return;
                    }
                    error => {
                        let detail = error
                            .err()
                            .unwrap_or_else(|| "Empty compression summary".into());
                        diagnostics.record(
                            "warning",
                            "terminal.compress_attempt_failed",
                            "Round compression attempt failed",
                            json!({"error":detail,"attempt":attempt})
                                .as_object()
                                .unwrap(),
                        );
                    }
                }
            }
        }));
        Ok(())
    }
    pub async fn finish_generation(&self, ui: &dyn CommandUi) -> Result<(), String> {
        std::future::poll_fn(|cx| {
            let mut tasks = self.tasks.lock();
            let Some(task) = &mut tasks.compression else {
                return std::task::Poll::Ready(Ok(()));
            };
            let result = std::pin::Pin::new(task).poll(cx);
            if result.is_ready() {
                tasks.compression = None;
            }
            result
        })
        .await
        .map_err(|e| e.to_string())?;
        let recap = self.tasks.lock().recap.take();
        if let Some(task) = recap {
            let text = task.await.map_err(|e| e.to_string())??;
            if !text.trim().is_empty() {
                ui.notice(text);
            }
        }
        Ok(())
    }
    pub async fn apply_pending_round_compress(
        &self,
        run: Arc<dyn FrontendAgentRun>,
        service: &FrontendMaintenanceService,
        diagnostics: &dyn DiagnosticSink,
        ui: &dyn CommandUi,
    ) -> Result<bool, String> {
        let Some(pending) = self.tasks.lock().pending.take() else {
            return Ok(false);
        };
        let Some(session) = run.session() else {
            return Ok(false);
        };
        if !service.source_is_current(
            &mut session.lock(),
            &pending.session_id,
            pending.tail_index,
            &pending.history,
        )? {
            self.tasks.lock().scheduled_round = 0;
            diagnostics.record(
                "info",
                "terminal.compress_stale",
                "Compression summary dropped because history changed",
                &Default::default(),
            );
            return Ok(false);
        }
        match service
            .commit_compression(
                run,
                session,
                &pending.summary,
                pending.tail_index,
                &pending.model,
            )
            .await
        {
            Ok(session) => {
                let mut tasks = self.tasks.lock();
                let (rounds, saved_summary) = {
                    let session = session.lock();
                    let summary = session
                        .latest_compression()
                        .ok_or("Missing compression record")?
                        .summary
                        .clone();
                    (session.compression_round_count(), summary)
                };
                tasks.last_compression = Some(rounds);
                tasks.scheduled_round = rounds;
                ui.print_static(format!("{}\n\n", saved_summary.trim()));
                diagnostics.record(
                    "info",
                    "terminal.compress_applied",
                    "Round compression applied",
                    json!({"rounds":rounds}).as_object().unwrap(),
                );
                Ok(true)
            }
            Err(error) => {
                self.tasks.lock().scheduled_round = 0;
                diagnostics.record(
                    "warning",
                    "terminal.compress_apply_failed",
                    "Compression could not be applied",
                    json!({"error":error}).as_object().unwrap(),
                );
                Ok(false)
            }
        }
    }
}

pub fn autoprune_profile(
    policy: &AutoprunePolicy,
    capabilities: &crate::core::models::providers::ModelCapabilities,
) -> Result<Option<String>, String> {
    const FEATURE: &str = "autoprune_safety_compress";
    if !policy.applies(FEATURE, Some(capabilities)) {
        return Ok(None);
    }
    let profile = policy.feature_profile(FEATURE);
    Ok(truthy(&policy.profile_get(&profile, FEATURE, true.into())?).then_some(profile))
}

pub fn context_window(providers: &ProviderService, settings: &dyn SettingsPort) -> i64 {
    let value = |key: &str| {
        settings
            .get(key, Value::Null)
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    let (provider, model) = (value("active_api"), value("active_api_model"));
    model_window(providers, &provider, &model)
}
fn model_window(providers: &ProviderService, provider: &str, model: &str) -> i64 {
    providers
        .get_provider(provider)
        .and_then(|view| {
            view.models
                .into_iter()
                .find(|known| known.model_id == model)
        })
        .map(|found| found.context_window)
        .filter(|window| *window != 0)
        .unwrap_or(DEFAULT_CONTEXT_LIMIT)
        .max(1)
}
