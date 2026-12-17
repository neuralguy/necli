use std::sync::Arc;

/// Connect cancellation to a managed shell job
pub trait CancellationSource: Send + Sync {
    /// Bind the currently executing managed job
    fn bind_job(&self, job_id: &str);
    /// Clear a job when it is still bound
    fn clear_job(&self, job_id: &str);
    /// Request cancellation of current work
    fn cancel(&self);
}

/// Create an independent cancellation source
pub trait CancellationSourceFactory: Send + Sync {
    /// Return a new cancellation source
    fn call(&self) -> Arc<dyn CancellationSource>;
}

/// Expose execution state and cancellation for one subagent
pub trait SubagentControlPort: Send + Sync {
    fn cancel_scope(&self) -> Arc<dyn CancellationSource>;
    fn cancel_requested(&self) -> bool;
    fn in_tool_thread(&self) -> bool;
    /// Bind cancellation to an asynchronous task
    fn bind_task(&self, task: Option<Arc<dyn CancellationTask>>);
    /// Bind a runtime cancellation callback
    fn bind_cancel(&self, callback: Option<Arc<dyn Fn(bool) + Send + Sync>>);
    /// Record whether a synchronous tool is active
    fn set_in_tool_thread(&self, in_tool_thread: bool);
    /// Request cancellation and report whether it was accepted
    fn request_cancel(&self) -> bool;
}

/// Cancellation hook for the active asynchronous task, independent of an executor.
pub trait CancellationTask: Send + Sync {
    fn cancel(&self);
}
impl CancellationTask for tokio::task::AbortHandle {
    fn cancel(&self) {
        self.abort();
    }
}
impl CancellationTask for Box<dyn Fn() + Send + Sync> {
    fn cancel(&self) {
        self()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn cancellation_reaches_the_bound_task() {
        let task = tokio::spawn(std::future::pending::<()>());
        let target: Arc<dyn CancellationTask> = Arc::new(task.abort_handle());
        target.cancel();
        assert!(task.await.unwrap_err().is_cancelled());
    }
}
