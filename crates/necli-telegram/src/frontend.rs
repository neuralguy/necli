use crate::{
    bridge::TelegramBridge,
    commands::{register_tg_menu, TelegramMenu, TelegramServices},
    menu_state::TelegramMenuState,
    poll::TelegramPollInteraction,
    presenter::TelegramEventHandler,
    projection::TelegramProjection,
    remote_control::TelegramRemoteControl,
};
use necli_application::{agent::runner::AgentRun, permissions::policy::ConfiguredPermissionPolicy};
use necli_core::ports::{desktop::DesktopControl, user_prompts::UserPromptRepository};
use parking_lot::{Mutex, RwLock};
use std::sync::Arc;

pub struct TelegramFrontend {
    pub terminal_run: std::sync::OnceLock<std::sync::Weak<AgentRun>>,
    pub terminal_startup_info: RwLock<Option<String>>,
    pub bridge: TelegramBridge,
    pub menu: RwLock<Arc<TelegramMenu>>,
    pub presenter: Arc<TelegramEventHandler>,
    pub permission_policy: Arc<ConfiguredPermissionPolicy>,
    pub services: Arc<TelegramServices>,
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

pub fn make_menu(
    bridge: TelegramBridge,
    services: Arc<TelegramServices>,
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
