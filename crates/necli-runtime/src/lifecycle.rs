use crate::{
    application::{
        agent::runtime::AgentRuntime,
        integrations::service::{IntegrationRuntime, IntegrationService, LspConfig, McpConfig},
        maintenance::scheduler::MaintenanceScheduler,
        providers::service::ProviderService,
    },
    infrastructure::{
        configuration::{data_cleanup::maybe_cleanup, logger, paths::ensure_dirs},
        tools::runtime::catalog::ToolRegistry,
    },
};
use futures::{
    future::{BoxFuture, Shared},
    FutureExt,
};
use parking_lot::Mutex;
use std::sync::Arc;

pub trait LifecycleIntegrations: Send + Sync {
    fn start(&self) -> Result<(i64, i64), String>;
    fn close(&self) -> Result<(), String>;
}

impl<R, M, L> LifecycleIntegrations for Mutex<IntegrationService<R, M, L>>
where
    R: IntegrationRuntime<Error = String> + Send,
    M: McpConfig + Send,
    L: LspConfig + Send,
{
    fn start(&self) -> Result<(i64, i64), String> {
        self.lock().start()
    }
    fn close(&self) -> Result<(), String> {
        self.lock().close()
    }
}

type StartupResult = Result<(i64, i64), String>;
type CloseResult = Result<(), String>;
type Startup = Shared<BoxFuture<'static, StartupResult>>;
type Close = Shared<BoxFuture<'static, CloseResult>>;

#[derive(Default)]
struct Resources {
    startup: Option<Startup>,
    runtime: Option<Arc<AgentRuntime>>,
    stall_monitor_started: bool,
}

enum State {
    Open(Resources),
    Closing(Close),
}

impl State {
    fn resources_mut(&mut self) -> Result<&mut Resources, String> {
        match self {
            Self::Open(resources) => Ok(resources),
            Self::Closing(_) => Err("Lifecycle is closed".into()),
        }
    }
}

/// Scope injectable operating-system effects to this lifecycle, not the process.
pub trait LifecycleOperations: Send + Sync {
    fn start_monitor(&self) {
        logger::start_stall_monitor()
    }
    fn stop_monitor(&self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async {
            logger::stop_stall_monitor_async().await;
            Ok(())
        })
    }
    fn cleanup(&self) -> Result<(), String> {
        maybe_cleanup();
        Ok(())
    }
}
struct DefaultLifecycleOperations;
impl LifecycleOperations for DefaultLifecycleOperations {}

/// Own application initialization, integrations, and maintenance lifetime.
pub struct ApplicationLifecycle {
    pub registry: Arc<ToolRegistry>,
    pub integrations: Arc<dyn LifecycleIntegrations>,
    pub maintenance: Mutex<MaintenanceScheduler>,
    operations: Arc<dyn LifecycleOperations>,
    state: Mutex<State>,
}

impl ApplicationLifecycle {
    pub fn new(
        registry: Arc<ToolRegistry>,
        integrations: Arc<dyn LifecycleIntegrations>,
    ) -> Arc<Self> {
        Self::with_operations(registry, integrations, Arc::new(DefaultLifecycleOperations))
    }

    pub fn with_operations(
        registry: Arc<ToolRegistry>,
        integrations: Arc<dyn LifecycleIntegrations>,
        operations: Arc<dyn LifecycleOperations>,
    ) -> Arc<Self> {
        Arc::new(Self {
            registry,
            integrations,
            maintenance: Mutex::new(MaintenanceScheduler::new()),
            operations,
            state: Mutex::new(State::Open(Resources::default())),
        })
    }

    pub fn initialize_data(&self) -> Result<(), String> {
        Self::initialize_data_with(|warning| ensure_dirs(Some(warning)))
    }

    pub fn initialize_data_with(
        bootstrap: impl FnOnce(&mut dyn FnMut(&str)) -> std::io::Result<()>,
    ) -> Result<(), String> {
        bootstrap(&mut |warning| logger::logger.warning(warning)).map_err(|e| e.to_string())
    }

    pub async fn start(&self, monitor_stalls: bool) -> StartupResult {
        let startup = {
            let mut state = self.state.lock();
            let resources = state.resources_mut()?;
            if monitor_stalls && !resources.stall_monitor_started {
                self.operations.start_monitor();
                resources.stall_monitor_started = true;
            }
            resources
                .startup
                .get_or_insert_with(|| {
                    let integrations = self.integrations.clone();
                    let owned = tokio::task::spawn_blocking(move || integrations.start());
                    async move { owned.await.map_err(|e| e.to_string())? }
                        .boxed()
                        .shared()
                })
                .clone()
        };
        startup.await
    }

    pub fn attach_runtime(&self, runtime: Arc<AgentRuntime>) -> Result<(), String> {
        let mut state = self.state.lock();
        let resources = state.resources_mut()?;
        if let Some(attached) = &resources.runtime {
            return if Arc::ptr_eq(attached, &runtime) {
                Ok(())
            } else {
                Err("Lifecycle already owns a different runtime".into())
            };
        }
        let handle = tokio::runtime::Handle::try_current().map_err(|e| e.to_string())?;
        runtime.background.register_event_loop(Arc::new(handle));
        resources.runtime = Some(runtime);
        Ok(())
    }

    pub fn start_maintenance(
        &self,
        providers: Option<Arc<ProviderService>>,
        provider_ids: Vec<String>,
        update_check: Option<Box<dyn FnOnce() -> Result<(), String> + Send>>,
    ) {
        // Serialize scheduling with the transition to Closing. Otherwise an
        // update or cleanup could start after the scheduler was already drained.
        let state = self.state.lock();
        if matches!(*state, State::Closing(_)) {
            return;
        }
        let mut scheduler = self.maintenance.lock();
        let operations = self.operations.clone();
        scheduler.schedule_threaded("data-cleanup", move || operations.cleanup());
        if let Some(update_check) = update_check {
            scheduler.schedule_threaded("update-check", update_check);
        }
        if let Some(providers) = providers {
            for id in provider_ids {
                let providers = providers.clone();
                let name = format!("provider-usage:{id}");
                scheduler.schedule(&name, async move {
                    providers.refresh_usage(&id, false).await.map(|_| ())
                });
            }
        }
    }

    async fn close_owned_resources(self: Arc<Self>, resources: Resources) -> CloseResult {
        let mut result = Ok(());
        if let Some(startup) = resources.startup {
            if let Err(error) = startup.await {
                result = Err(error);
            }
        }
        if resources.stall_monitor_started {
            if let Err(error) = self.operations.stop_monitor().await {
                result = Err(error);
            }
        }
        let mut maintenance = std::mem::take(&mut *self.maintenance.lock());
        if let Err(error) = maintenance.close().await {
            result = Err(error);
        }
        let integrations = self.integrations.clone();
        let integrations = tokio::task::spawn_blocking(move || integrations.close())
            .await
            .map_err(|e| e.to_string())
            .and_then(|r| r);
        if let Err(error) = integrations {
            result = Err(error);
        }
        if let Some(runtime) = resources.runtime {
            runtime.close().await;
        }
        result
    }

    /// Stop resources once even when individual waiters are cancelled.
    pub async fn close(self: &Arc<Self>) -> CloseResult {
        let closing = {
            let mut state = self.state.lock();
            match &mut *state {
                State::Closing(closing) => closing.clone(),
                State::Open(resources) => {
                    let resources = std::mem::take(resources);
                    let task = tokio::spawn(self.clone().close_owned_resources(resources));
                    let closing = async move { task.await.map_err(|e| e.to_string())? }
                        .boxed()
                        .shared();
                    *state = State::Closing(closing.clone());
                    closing
                }
            }
        };
        closing.await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    #[derive(Default)]
    struct CountingIntegrations {
        starts: AtomicUsize,
        closes: AtomicUsize,
        fail: bool,
    }
    impl LifecycleIntegrations for CountingIntegrations {
        fn start(&self) -> StartupResult {
            self.starts.fetch_add(1, Ordering::Relaxed);
            if self.fail {
                Err("start failed".into())
            } else {
                Ok((2, 3))
            }
        }
        fn close(&self) -> CloseResult {
            self.closes.fetch_add(1, Ordering::Relaxed);
            Ok(())
        }
    }

    #[tokio::test]
    async fn startup_and_shutdown_run_once_for_concurrent_waiters() {
        let integrations = Arc::new(CountingIntegrations::default());
        let lifecycle =
            ApplicationLifecycle::new(Arc::new(ToolRegistry::new()), integrations.clone());
        assert_eq!(
            tokio::join!(lifecycle.start(false), lifecycle.start(false)),
            (Ok((2, 3)), Ok((2, 3)))
        );
        assert_eq!(integrations.starts.load(Ordering::Relaxed), 1);
        assert_eq!(
            tokio::join!(lifecycle.close(), lifecycle.close()),
            (Ok(()), Ok(()))
        );
        assert_eq!(integrations.closes.load(Ordering::Relaxed), 1);
        assert_eq!(
            lifecycle.start(false).await,
            Err("Lifecycle is closed".into())
        );
    }

    #[tokio::test]
    async fn failed_startup_still_closes_integrations() {
        let integrations = Arc::new(CountingIntegrations {
            fail: true,
            ..Default::default()
        });
        let lifecycle =
            ApplicationLifecycle::new(Arc::new(ToolRegistry::new()), integrations.clone());
        assert_eq!(lifecycle.start(false).await, Err("start failed".into()));
        assert_eq!(lifecycle.close().await, Err("start failed".into()));
        assert_eq!(integrations.closes.load(Ordering::Relaxed), 1);
    }
}
