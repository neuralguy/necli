use super::{headless_root::RuntimeComposition, messenger_root::MessengerServices};
use crate::application::agent::runner::AgentRun;
use necli_telegram_bridge::{bridge::BotFactory, composition::compose_telegram_bridge};
use std::sync::Arc;

pub use necli_telegram_bridge::{
    composition::{
        create_telegram_frontend, create_telegram_frontend_with_transcriber, create_telegram_pool,
        TelegramFrontendOptions,
    },
    frontend::{
        start_bridge as start_terminal_telegram, start_bridge_with as start_terminal_telegram_with,
        TelegramFrontend,
    },
};

pub(crate) fn compose_terminal_telegram(
    services: Arc<MessengerServices>,
    composition: &RuntimeComposition,
    workdir: &str,
    run: Arc<AgentRun>,
    bot_factory: Option<BotFactory>,
) -> Result<Arc<TelegramFrontend>, String> {
    compose_telegram_bridge(
        services,
        composition.user_prompts.clone(),
        composition.background.clone(),
        workdir,
        run,
        bot_factory,
    )
}

pub async fn create_terminal_telegram_with_factory(
    services: Arc<MessengerServices>,
    composition: &RuntimeComposition,
    workdir: &str,
    run: Arc<AgentRun>,
    bot_factory: Option<BotFactory>,
) -> Result<Arc<TelegramFrontend>, String> {
    let frontend = compose_terminal_telegram(services, composition, workdir, run, bot_factory)?;
    start_terminal_telegram(&frontend).await;
    Ok(frontend)
}

pub async fn create_terminal_telegram(
    services: Arc<MessengerServices>,
    composition: &RuntimeComposition,
    workdir: &str,
    run: Arc<AgentRun>,
) -> Result<Arc<TelegramFrontend>, String> {
    create_terminal_telegram_with_factory(services, composition, workdir, run, None).await
}
