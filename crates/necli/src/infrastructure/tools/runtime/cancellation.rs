use crate::core::ports::{background::BackgroundProcessControl, cancellation::CancellationSource};
use parking_lot::Mutex;
use std::sync::Arc;
#[derive(Default)]
struct State {
    cancelled: bool,
    job_id: Option<String>,
}
/// Cancel only the managed job bound to this execution.
pub struct CancellationScope {
    processes: Arc<dyn BackgroundProcessControl>,
    state: Mutex<State>,
}
impl CancellationScope {
    pub fn new(processes: Arc<dyn BackgroundProcessControl>) -> Self {
        Self {
            processes,
            state: Mutex::default(),
        }
    }
}
impl CancellationSource for CancellationScope {
    fn bind_job(&self, job_id: &str) {
        let cancelled = {
            let mut state = self.state.lock();
            state.job_id = Some(job_id.to_string());
            state.cancelled
        };
        if cancelled {
            self.processes.cancel_background(job_id);
        }
    }
    fn clear_job(&self, job_id: &str) {
        let mut state = self.state.lock();
        if state.job_id.as_deref() == Some(job_id) {
            state.job_id = None
        }
    }
    fn cancel(&self) {
        let id = {
            let mut state = self.state.lock();
            state.cancelled = true;
            state.job_id.clone()
        };
        if let Some(id) = id {
            self.processes.cancel_background(&id);
        }
    }
}
