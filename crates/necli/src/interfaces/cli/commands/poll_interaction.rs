use crate::{
    core::{
        models::interaction::{PollAnswer, PollRequest},
        ports::interaction::UserInteractionPort,
    },
    interfaces::cli::ui::poll::run_poll,
};
use futures::future::BoxFuture;
use tokio::sync::mpsc;

pub struct TerminalInteractionPort {
    pub updates: mpsc::UnboundedSender<crate::interfaces::cli::ui::shell::ShellUpdate>,
}

impl UserInteractionPort for TerminalInteractionPort {
    fn poll(&self, request: PollRequest) -> BoxFuture<'_, Result<Vec<PollAnswer>, String>> {
        Box::pin(run_poll(&self.updates, request.steps))
    }
}
