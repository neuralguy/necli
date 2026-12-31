//! Local operator commands stay separate from the model's background queue.
use crate::{
    application::frontend::runtime::FrontendRuntimeService,
    core::{models::tools::ToolResult, ports::background::BackgroundProcessControl},
    infrastructure::tools::shell::shell_environment,
};
use std::sync::Arc;

struct CancelJob(Arc<dyn BackgroundProcessControl>, Option<String>);
impl Drop for CancelJob {
    fn drop(&mut self) {
        if let Some(id) = &self.1 {
            self.0.cancel_background(id);
        }
    }
}
pub async fn run_owned_shell(
    command: &str,
    runtime: &FrontendRuntimeService,
    processes: Arc<dyn BackgroundProcessControl>,
) -> Result<ToolResult, String> {
    let cwd = runtime.working_directory().to_string_lossy().into_owned();
    let job_id = processes.start_background(
        command,
        &cwd,
        shell_environment(&cwd),
        "",
        false,
        false,
        3600.,
        None,
        true,
    )?;
    let mut guard = CancelJob(processes.clone(), Some(job_id.clone()));
    let result = tokio::task::spawn_blocking(move || processes.wait_background_result(&job_id))
        .await
        .map_err(|e| e.to_string())?;
    guard.1 = None;
    Ok(result)
}
