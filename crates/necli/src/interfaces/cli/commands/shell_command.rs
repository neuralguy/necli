use crate::{
    core::{
        models::{
            background::BackgroundJobSnapshot,
            tools::{ToolCall, ToolResult},
        },
        ports::background::BackgroundProcessControl,
    },
    infrastructure::tools::shell::shell_environment,
    interfaces::cli::ui::{
        agent::background_view::BackgroundTaskView, rows::ActivityRowSpec, shell::ShellUpdate,
    },
};
use parking_lot::{Condvar, Mutex};
use serde_json::json;
use std::{
    path::Path,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::{Duration, Instant},
};
use tokio::sync::mpsc;

#[derive(Default)]
struct Completed {
    done: Mutex<bool>,
    notify: Condvar,
}
struct NotifyCompleted(Arc<Completed>);
impl Drop for NotifyCompleted {
    fn drop(&mut self) {
        *self.0.done.lock() = true;
        self.0.notify.notify_all();
    }
}

struct BackgroundGuard {
    owner: Arc<dyn BackgroundProcessControl>,
    job: String,
    row: String,
    updates: mpsc::UnboundedSender<ShellUpdate>,
    active: Arc<AtomicBool>,
    completed: Arc<Completed>,
    cancel: bool,
}
impl Drop for BackgroundGuard {
    fn drop(&mut self) {
        if self.cancel {
            self.owner.cancel_background(&self.job);
            // Tokio cancels a future by dropping it. The native waiter owns
            // disposal of the job and uses a separate blocking worker.
            let deadline = Instant::now() + Duration::from_secs(5);
            let mut done = self.completed.done.lock();
            while !*done {
                let left = deadline.saturating_duration_since(Instant::now());
                if left.is_zero() || self.completed.notify.wait_for(&mut done, left).timed_out() {
                    break;
                }
            }
        }
        self.active.store(false, Ordering::Release);
        let _ = self
            .updates
            .send(ShellUpdate::DetachActivityRow(self.row.clone()));
    }
}

/// Execute a direct terminal command without adding it to the model conversation.
pub async fn run_shell_command(
    command: &str,
    cwd: &Path,
    processes: Arc<dyn BackgroundProcessControl>,
    updates: &mpsc::UnboundedSender<ShellUpdate>,
) -> Result<(), String> {
    if command.trim().is_empty() {
        return Ok(());
    }
    let cwd = cwd.to_string_lossy();
    let job = processes.start_background(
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
    let active = Arc::new(AtomicBool::new(true));
    let completed = Arc::new(Completed::default());
    let row = format!("terminal-shell-{job}");
    let mut guard = BackgroundGuard {
        owner: processes.clone(),
        job: job.clone(),
        row: row.clone(),
        updates: updates.clone(),
        active: active.clone(),
        completed: completed.clone(),
        cancel: true,
    };
    let entry = processes
        .snapshot(&job)
        .unwrap_or_else(|| BackgroundJobSnapshot {
            id: job.clone(),
            command: command.into(),
            cwd: cwd.to_string(),
            status: "running".into(),
            ..Default::default()
        });
    let view = BackgroundTaskView::new(entry, Some(Arc::downgrade(&processes)));
    let label = format!(
        "!{}",
        command.split_whitespace().collect::<Vec<_>>().join(" ")
    );
    let open_updates = updates.downgrade();
    let cancel_view = view.clone();
    let _ = updates.send(ShellUpdate::AttachActivityRow(ActivityRowSpec {
        key: row,
        kind: "task",
        summary_count: 1,
        animated: false,
        label: Box::new(move || label.clone()),
        open: Box::new(move || {
            if active.load(Ordering::Acquire) {
                if let (Some(updates), Some(overlay)) = (open_updates.upgrade(), view.open()) {
                    let _ = updates.send(ShellUpdate::ActivityOverlay(Box::new(
                        overlay.close_when_owner_finishes(active.clone()),
                    )));
                }
            }
        }),
        cancel: Some(Box::new(move || cancel_view.cancel())),
    }));

    let result = tokio::task::spawn_blocking(move || {
        let _notify = NotifyCompleted(completed);
        processes.wait_background_result(&job)
    })
    .await
    .map_err(|e| e.to_string())?;
    guard.cancel = false;
    drop(guard);
    let call = ToolCall {
        command: command.into(),
        tool_name: "shell".into(),
        args: json!({"command":command,"background":false})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    };
    let _ = updates.send(ShellUpdate::DirectShellOutput(call, Box::new(result)));
    Ok(())
}

/// Render a completed direct command with exactly one separating blank row.
pub fn render_direct_shell_output(
    call: &ToolCall,
    result: &ToolResult,
    width: usize,
) -> crate::interfaces::cli::ui::agent::renderer_primitives::Lines {
    use crate::interfaces::cli::ui::agent::{
        projection::CliAgentProjection, tool_view::_show_tool_compact,
    };
    let projection = CliAgentProjection::default();
    let mut rows = _show_tool_compact(&projection, call, Some(result), false, "!", width);
    while rows
        .last()
        .is_some_and(|line| line.spans.iter().all(|span| span.content.trim().is_empty()))
    {
        rows.pop();
    }
    rows.push(ratatui::text::Line::default());
    rows
}
