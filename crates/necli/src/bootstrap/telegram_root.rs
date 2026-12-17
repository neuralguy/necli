use super::{
    headless_root::RuntimeComposition,
    messenger_root::{serve_messenger, MessengerServices, MessengerSession},
    telegram_frontend::{
        create_telegram_frontend, create_telegram_pool, TelegramFrontend, TelegramFrontendOptions,
    },
};
use crate::{
    application::{agent::runner::AgentRun, frontend::maintenance::FrontendMaintenanceService},
    interfaces::telegram::session::TelegramSession,
};
use futures::future::BoxFuture;
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};
struct OwnedSession {
    session: Arc<TelegramSession>,
    frontend: Arc<TelegramFrontend>,
}
impl MessengerSession for OwnedSession {
    fn serve(&self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(self.session.serve())
    }
    fn close(&self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async move {
            self.session.stop().await;
            self.session.unbind();
            self.frontend.close().await
        })
    }
}
pub fn _telegram_session(
    run: Arc<AgentRun>,
    services: Arc<MessengerServices>,
    maintenance: FrontendMaintenanceService,
    composition: &RuntimeComposition,
    workdir: &Path,
) -> Result<Box<dyn MessengerSession>, String> {
    let pool = create_telegram_pool(
        &*services.settings,
        &*services.diagnostics,
        &workdir.to_string_lossy(),
    )?;
    let frontend = create_telegram_frontend(
        services,
        composition.user_prompts.clone(),
        TelegramFrontendOptions {
            pool: Some(pool),
            desktop: None,
            shell_processes: Some(composition.background.clone()),
            ..Default::default()
        },
    );
    let (poll, permission_policy) = frontend.interactions();
    let session = TelegramSession::new(
        run,
        maintenance,
        frontend.bridge.clone(),
        frontend.presenter.clone(),
        poll,
        permission_policy,
    );
    Ok(Box::new(OwnedSession { session, frontend }))
}
pub async fn _serve_telegram(workdir: PathBuf) -> Result<(), String> {
    serve_messenger(workdir, "Telegram", _telegram_session).await
}
pub async fn start_telegram(workdir: PathBuf) -> Result<(), String> {
    _serve_telegram(workdir).await
}
