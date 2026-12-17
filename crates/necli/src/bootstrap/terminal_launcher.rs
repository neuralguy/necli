use crate::interfaces::cli::commands::interactive::{
    InteractiveLauncher, InteractiveOptions, LaunchResult,
};
use futures::future::LocalBoxFuture;

pub type LaunchTerminal =
    fn(InteractiveOptions, String) -> LocalBoxFuture<'static, Result<(), String>>;

/// Bind the native launcher while keeping Clap parsing independent of runtime services.
pub struct BoundInteractiveInvocation {
    launch: LaunchTerminal,
}
impl InteractiveLauncher for BoundInteractiveInvocation {
    fn launch(&self, options: InteractiveOptions, resume_command: String) -> LaunchResult<'_> {
        (self.launch)(options, resume_command)
    }
}
pub fn bind_interactive_invocation(launch: LaunchTerminal) -> Box<dyn InteractiveLauncher> {
    Box::new(BoundInteractiveInvocation { launch })
}
