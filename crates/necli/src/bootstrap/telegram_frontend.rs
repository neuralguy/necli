use super::{messenger_root::MessengerServices, messenger_shell::run_owned_shell};
use crate::{
    application::{
        permissions::policy::ConfiguredPermissionPolicy, telegram_pool::TelegramPoolService,
    },
    core::{
        model_mapper::value_text,
        ports::{
            background::BackgroundProcessControl, desktop::DesktopControl,
            diagnostics::DiagnosticSink, settings::SettingsPort,
            user_prompts::UserPromptRepository,
        },
    },
    infrastructure::{
        configuration::paths::BASE_DIR, desktop::DesktopAdapter,
        persistence::telegram_pool::SqliteTelegramPool,
        providers::groq_transcription::transcribe_audio,
    },
    interfaces::telegram::{
        bridge::{
            BotFactory, BridgeOptions, BridgeServices, RunShell, TelegramBridge, Transcriber,
        },
        commands::{register_tg_menu, TelegramMenu},
        menu_state::TelegramMenuState,
        permissions::TelegramPermissionBroker,
        poll::TelegramPollInteraction,
        presenter::TelegramEventHandler,
        projection::TelegramProjection,
        remote_control::TelegramRemoteControl,
    },
};
use parking_lot::{Mutex, RwLock};
use std::sync::Arc;
use uuid::Uuid;

pub struct TelegramFrontend {
    pub terminal_run:
        std::sync::OnceLock<std::sync::Weak<crate::application::agent::runner::AgentRun>>,
    pub terminal_startup_info: RwLock<Option<String>>,
    pub bridge: TelegramBridge,
    pub menu: RwLock<Arc<TelegramMenu>>,
    pub presenter: Arc<TelegramEventHandler>,
    pub permission_policy: Arc<ConfiguredPermissionPolicy>,
    pub services: Arc<MessengerServices>,
    pub user_prompts: Arc<dyn UserPromptRepository>,
}
impl TelegramFrontend {
    pub fn interactions(
        &self,
    ) -> (
        Arc<TelegramPollInteraction>,
        Arc<ConfiguredPermissionPolicy>,
    ) {
        (
            self.menu.read().poll.clone(),
            self.permission_policy.clone(),
        )
    }
    pub async fn connected(&self) {
        register_tg_menu(&self.menu.read())
    }
    pub fn can_switch(&self) -> bool {
        let menu = self.menu.read();
        if menu.state.data.lock().pending.is_some() || menu.poll.has_pending() {
            return false;
        }
        !self.services.background.running()
    }
    async fn close_menu(&self) {
        let menu = self.menu.read().clone();
        menu.state.close().await;
        menu.poll.close().await;
        if let Some(remote) = &menu.remote {
            remote.close().await
        }
    }
    pub async fn reset(&self) {
        self.close_menu().await;
        let desktop = self.menu.read().remote.as_ref().map(|r| r.desktop.clone());
        *self.menu.write() = make_menu(
            self.bridge.clone(),
            self.services.clone(),
            self.presenter.projection.clone(),
            self.user_prompts.clone(),
            desktop,
        );
    }
    /// Terminal-specific lifecycle notice is queued before the transport drains.
    pub async fn close_for_terminal(&self) -> Result<(), String> {
        if self.bridge.is_running() {
            self.bridge.send(self.bridge.t("tgm.agent_stopped"), true);
        }
        self.close().await
    }

    pub async fn close(&self) -> Result<(), String> {
        self.bridge.hooks.lock().on_disconnect = None;
        self.close_menu().await;
        self.bridge.stop().await
    }
}
fn make_menu(
    bridge: TelegramBridge,
    services: Arc<MessengerServices>,
    projection: Arc<Mutex<TelegramProjection>>,
    user_prompts: Arc<dyn UserPromptRepository>,
    desktop: Option<Arc<dyn DesktopControl>>,
) -> Arc<TelegramMenu> {
    let state = TelegramMenuState::new(services.diagnostics.clone());
    {
        let mut d = state.data.lock();
        d.runtime = Some(services.runtime.clone());
        d.projection = Some(projection.clone())
    }
    let poll = Arc::new(TelegramPollInteraction::new(bridge.clone(), state.clone()));
    let remote = desktop.map(|desktop| {
        Arc::new(TelegramRemoteControl::new(
            bridge.clone(),
            state.clone(),
            desktop,
        ))
    });
    Arc::new(TelegramMenu {
        bridge,
        state,
        services,
        projection,
        poll,
        remote,
        user_prompts,
    })
}
pub fn create_telegram_pool(
    settings: &dyn SettingsPort,
    diagnostics: &dyn DiagnosticSink,
    workdir: &str,
) -> Result<Arc<TelegramPoolService>, String> {
    let pool = TelegramPoolService {
        repository: Arc::new(SqliteTelegramPool::new(BASE_DIR.join("telegram"))?),
        instance_id: Uuid::new_v4().simple().to_string()[..12].into(),
        pid: std::process::id() as i64,
        workdir: workdir.into(),
    };
    if let Err(error) = pool.migrate(
        &value_text(&settings.get("telegram_bot_token", "".into())),
        &value_text(&settings.get("telegram_chat_id", "".into())),
    ) {
        if !error.starts_with("Invalid legacy bot token") && !error.starts_with("invalid literal") {
            return Err(error);
        }
        diagnostics.record(
            "warning",
            "telegram.pool.migration_failed",
            &error,
            &Default::default(),
        )
    }
    Ok(Arc::new(pool))
}
#[derive(Default)]
pub struct TelegramFrontendOptions {
    pub pool: Option<Arc<TelegramPoolService>>,
    pub desktop: Option<Arc<dyn DesktopControl>>,
    pub shell_processes: Option<Arc<dyn BackgroundProcessControl>>,
    pub bot_factory: Option<BotFactory>,
}
pub fn create_telegram_frontend(
    services: Arc<MessengerServices>,
    user_prompts: Arc<dyn UserPromptRepository>,
    opts: TelegramFrontendOptions,
) -> Arc<TelegramFrontend> {
    let settings = services.settings.clone();
    create_telegram_frontend_with_transcriber(
        services,
        user_prompts,
        opts,
        Arc::new(move |key, filename, audio| {
            let settings = settings.clone();
            Box::pin(async move { transcribe_audio(&*settings, &key, &filename, &audio).await })
        }),
    )
}
/// Compose alternate voice I/O without replacing any command, bot, session,
/// permission or language-setting logic.
pub fn create_telegram_frontend_with_transcriber(
    services: Arc<MessengerServices>,
    user_prompts: Arc<dyn UserPromptRepository>,
    opts: TelegramFrontendOptions,
    transcriber: Transcriber,
) -> Arc<TelegramFrontend> {
    let runtime = services.runtime.clone();
    let projection = Arc::new(Mutex::new(TelegramProjection::new(
        Some(Arc::new(move || runtime.session())),
        Some(services.settings.clone()),
    )));
    let run_shell = opts.shell_processes.clone().map(|processes| {
        let runtime = services.runtime.clone();
        let adapter: RunShell = Arc::new(move |command| {
            let processes = processes.clone();
            let runtime = runtime.clone();
            Box::pin(async move { run_owned_shell(&command, &runtime, processes).await })
        });
        adapter
    });
    let bridge = TelegramBridge::new(
        BridgeServices::frontend(&services),
        BridgeOptions {
            pool: opts.pool,
            projection: Some(projection.clone()),
            processes: opts.shell_processes,
            bot_factory: opts.bot_factory,
            run_shell,
            transcribe_voice: Some(transcriber),
        },
    );
    let desktop_control = opts.desktop.is_some();
    let menu = make_menu(
        bridge.clone(),
        services.clone(),
        projection.clone(),
        user_prompts.clone(),
        opts.desktop,
    );
    let presenter = Arc::new(TelegramEventHandler::new(
        bridge.clone(),
        projection,
        services.settings.clone(),
    ));
    let permissions = services.permissions.clone();
    let permission_policy = Arc::new(ConfiguredPermissionPolicy {
        decision_lookup: Arc::new(move |op| {
            permissions
                .as_ref()
                .map(|p| p.get_decision(op))
                .unwrap_or_else(|| "ask".into())
        }),
        confirmation_policy: Arc::new(TelegramPermissionBroker::new(Arc::new(bridge.clone()))),
    });
    let frontend = Arc::new(TelegramFrontend {
        terminal_run: Default::default(),
        terminal_startup_info: Default::default(),
        bridge: bridge.clone(),
        menu: RwLock::new(menu),
        presenter,
        permission_policy,
        services,
        user_prompts,
    });
    let mut hooks = bridge.hooks.lock();
    if desktop_control {
        let weak = Arc::downgrade(&frontend);
        hooks.on_disconnect = Some(Arc::new(move || {
            let owner = weak.upgrade();
            Box::pin(async move {
                if let Some(f) = owner {
                    f.reset().await
                }
                Ok(())
            })
        }));
    }
    let weak = Arc::downgrade(&frontend);
    hooks.on_connect = Some(Arc::new(move || {
        let owner = weak.upgrade();
        Box::pin(async move {
            if let Some(f) = owner {
                f.connected().await
            }
            Ok(())
        })
    }));
    let weak = Arc::downgrade(&frontend);
    hooks.can_switch = Some(Arc::new(move || {
        weak.upgrade().is_some_and(|f| f.can_switch())
    }));
    frontend
}

/// The terminal and the optional messenger share the same services and run.
/// A failed transport connection leaves the local catalog usable for repair.
pub async fn create_terminal_telegram(
    services: Arc<MessengerServices>,
    composition: &super::headless_root::RuntimeComposition,
    workdir: &str,
    run: Arc<crate::application::agent::runner::AgentRun>,
) -> Result<Arc<TelegramFrontend>, String> {
    create_terminal_telegram_with_factory(services, composition, workdir, run, None).await
}
pub async fn create_terminal_telegram_with_factory(
    services: Arc<MessengerServices>,
    composition: &super::headless_root::RuntimeComposition,
    workdir: &str,
    run: Arc<crate::application::agent::runner::AgentRun>,
    bot_factory: Option<BotFactory>,
) -> Result<Arc<TelegramFrontend>, String> {
    let frontend = compose_terminal_telegram(services, composition, workdir, run, bot_factory)?;
    start_terminal_telegram(frontend.as_ref()).await;
    Ok(frontend)
}

/// Create the local catalog without waiting for an external Bot API call.
/// The interactive terminal owns the connection task and cancels it on exit.
pub(crate) fn compose_terminal_telegram(
    services: Arc<MessengerServices>,
    composition: &super::headless_root::RuntimeComposition,
    workdir: &str,
    run: Arc<crate::application::agent::runner::AgentRun>,
    bot_factory: Option<BotFactory>,
) -> Result<Arc<TelegramFrontend>, String> {
    let pool = create_telegram_pool(
        services.settings.as_ref(),
        services.diagnostics.as_ref(),
        workdir,
    )?;
    let frontend = create_telegram_frontend(
        services,
        composition.user_prompts.clone(),
        TelegramFrontendOptions {
            pool: Some(pool),
            desktop: Some(Arc::new(DesktopAdapter::new())),
            bot_factory,
            shell_processes: Some(composition.background.clone()),
        },
    );
    let _ = frontend.terminal_run.set(Arc::downgrade(&run));
    Ok(frontend)
}

/// Connect the owner's selected bot and publish the run-local start notice.
pub async fn start_terminal_telegram(frontend: &TelegramFrontend) {
    start_terminal_telegram_with(frontend, frontend.bridge.set_enabled(true)).await;
}

pub async fn start_terminal_telegram_with(
    frontend: &TelegramFrontend,
    connect: impl std::future::Future<Output = Result<(bool, String), String>>,
) {
    *frontend.terminal_startup_info.write() = None;
    let bridge = &frontend.bridge;
    let enabled = bridge.pool_state.lock().enabled;
    if !enabled {
        return;
    }
    match connect.await {
        Ok((true, info)) => {
            *frontend.terminal_startup_info.write() = Some(info);
            bridge.send(bridge.t("tgm.agent_started"), true);
        }
        Ok((false, info)) => bridge.record(
            "warning", "terminal.telegram_start_failed", "Telegram startup failed",
            serde_json::json!({"error":info}),
        ),
        Err(error) => bridge.record(
            "error", "terminal.telegram_start_failed", "Telegram startup failed",
            serde_json::json!({"error":error,"error_type":"RuntimeError",
                "traceback":format!("RuntimeError: {error}\n{}", std::backtrace::Backtrace::capture())}),
        ),
    }
}
