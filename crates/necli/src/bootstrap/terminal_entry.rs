use super::{
    headless_root::{build_headless_invocation, build_serve_invocation, IntegrationFactory},
    integrations::create_integration_service,
};
use crate::{
    cli::CliComposition,
    interfaces::{
        cli::commands::interactive::InteractiveLauncher,
        headless::{
            command::{HeadlessRun, PreparedHeadless, RunOptions},
            server::ServeInvocation,
        },
        telegram::command::TelegramInvocation,
    },
};
use std::sync::Arc;

fn integrations() -> IntegrationFactory {
    Arc::new(|registry| create_integration_service(registry))
}

pub fn deferred_serve_invocation<'a>() -> ServeInvocation<'a> {
    build_serve_invocation(integrations(), None)
}

/// Compose each frontend only after Clap has selected and validated it.
pub struct NativeComposition;

impl CliComposition for NativeComposition {
    fn terminal(&self) -> Result<Box<dyn InteractiveLauncher + '_>, String> {
        Ok(super::terminal_root::build_terminal_invocation())
    }

    fn headless(&self, options: &RunOptions, key: &str) -> Result<Box<dyn HeadlessRun>, String> {
        necli_runtime::process::start_logging(None);
        super::process::enable_windows_virtual_terminal();
        let control = options.control.clone();
        let invocation = build_headless_invocation(
            integrations(),
            None,
            Some(Arc::new(move || control.cancelled())),
        )?;
        Ok(Box::new(PreparedHeadless::from_cli(
            invocation, options, key,
        )?))
    }

    fn serve(&self) -> Result<ServeInvocation<'_>, String> {
        Ok(deferred_serve_invocation())
    }

    fn telegram(&self) -> Result<TelegramInvocation<'_>, String> {
        Ok(TelegramInvocation::Start(Box::new(|workdir| {
            Box::pin(super::telegram_root::start_telegram(workdir))
        })))
    }
}
