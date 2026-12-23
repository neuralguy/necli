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
        frontend::make_menu,
        permissions::TelegramPermissionBroker,
        presenter::TelegramEventHandler,
        projection::TelegramProjection,
    },
};
use parking_lot::{Mutex, RwLock};
use std::sync::Arc;
use uuid::Uuid;

pub use necli_telegram::frontend::{
    start_terminal_telegram, start_terminal_telegram_with, TelegramFrontend,
};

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
