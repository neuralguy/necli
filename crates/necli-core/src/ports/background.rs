use super::events::EventSink;
use crate::models::{
    background::{BackgroundJobSnapshot, BackgroundJobState, BackgroundTaskNotification},
    tools::ToolResult,
};
use indexmap::IndexMap;
use std::{
    future::Future,
    pin::Pin,
    sync::{Arc, Mutex},
    task::{Context, Poll, Waker},
};

pub type JobObserver = Arc<dyn Fn(BackgroundJobSnapshot, &str) + Send + Sync>;

#[derive(Debug, Clone, PartialEq)]
pub enum BackgroundDelivery {
    ToolResult(ToolResult),
    BackgroundTaskNotification(BackgroundTaskNotification),
}

/// Own completion delivery and external asynchronous work
pub trait BackgroundManager: Send + Sync {
    /// Report whether running or undelivered background work remains
    fn running(&self) -> bool;
    /// Return completed notifications and external results without changing identity
    fn drain(&self) -> Vec<BackgroundDelivery>;
    /// Retain an interruption marker until the next user turn without waking the agent
    fn record_interruption(&self, message: &str);
    /// Return and clear interruption markers for the current conversation
    fn consume_interruptions(&self) -> Vec<String>;
    /// Drop old-session notifications without killing observable shell processes
    fn discard_delivery(&self);
    /// Bind the asynchronous completion loop
    fn register_event_loop(&self, r#loop: Arc<dyn CompletionLoop>);
    /// Return the event for finished work, including cancellation without a result
    fn get_finish_event(&self) -> Option<Arc<FinishEvent>>;
    /// Clear completion notification when safe or forced
    /// Defaults: force=False
    fn clear_finish_event(&self, force: bool);
    /// Report undelivered completed work
    fn has_pending_finished(&self) -> bool;
    /// Record external work starting
    fn register_external_work(&self);
    /// Record external work finishing
    fn finish_external_work(&self);
    /// Queue a completed external tool result
    fn publish_external_result(&self, result: ToolResult);
    /// Replace the lifecycle event recipient
    fn bind_event_sink(&self, event_sink: Arc<dyn EventSink>);
    /// Close owned background work
    fn close(&self);
}

/// Control managed shell processes without exposing process objects
pub trait BackgroundProcessControl: Send + Sync {
    /// Start a managed shell command and return its job identifier
    /// Defaults: source_tool_call_id='', visible=True, deliver_result=True, timeout=3600, argv=None, retain_full_output=False
    fn start_background(
        &self,
        command: &str,
        cwd: &str,
        env: IndexMap<String, String>,
        source_tool_call_id: &str,
        visible: bool,
        deliver_result: bool,
        timeout: f64,
        argv: Option<Vec<String>>,
        retain_full_output: bool,
    ) -> Result<String, String>;
    /// Wait synchronously for one managed result
    fn wait_background_result(&self, job_id: &str) -> ToolResult;
    /// Request cancellation of one managed job
    fn cancel_background(&self, job_id: &str) -> bool;
    /// Read the current immutable job state or report absence
    fn snapshot(&self, job_id: &str) -> Option<BackgroundJobSnapshot>;
    /// Read immutable job metadata without assembling retained output
    fn snapshot_job_state(&self, job_id: &str) -> Option<BackgroundJobState>;
    /// Read complete retained snapshots matching the requested job filters
    /// Defaults: job_id=None, visible_only=False, include_finished=True
    fn snapshots(
        &self,
        job_id: Option<&str>,
        visible_only: bool,
        include_finished: bool,
    ) -> Vec<BackgroundJobSnapshot>;
    /// Read retained output for one managed job
    /// Defaults: max_chars=None
    fn snapshot_job_output(&self, job_id: &str, max_chars: Option<i64>) -> String;
    /// Register a callback receiving immutable lifecycle snapshots
    fn add_job_observer(&self, callback: JobObserver);
}

/// Schedule completion callbacks on the owner loop from a worker thread.
pub trait CompletionLoop: Send + Sync {
    fn call_soon_threadsafe(&self, callback: Box<dyn FnOnce() + Send>);
}
impl CompletionLoop for tokio::runtime::Handle {
    fn call_soon_threadsafe(&self, callback: Box<dyn FnOnce() + Send>) {
        self.spawn(async move {
            callback();
        });
    }
}
impl CompletionLoop for Box<dyn Fn(Box<dyn FnOnce() + Send>) + Send + Sync> {
    fn call_soon_threadsafe(&self, callback: Box<dyn FnOnce() + Send>) {
        self(callback)
    }
}

#[derive(Default)]
struct FinishState {
    set: bool,
    generation: u64,
    next_id: u64,
    waiters: IndexMap<u64, Waker>,
}

/// Level-triggered event. One set wakes all current waiters, and newly
/// registered waiters observe the signalled state until it is cleared.
#[derive(Default)]
pub struct FinishEvent {
    state: Mutex<FinishState>,
}
impl FinishEvent {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn is_set(&self) -> bool {
        self.state.lock().unwrap().set
    }
    pub fn clear(&self) {
        self.state.lock().unwrap().set = false;
    }
    pub fn set(&self) {
        let waiters = {
            let mut state = self.state.lock().unwrap();
            if state.set {
                return;
            }
            state.set = true;
            state.generation = state.generation.wrapping_add(1);
            std::mem::take(&mut state.waiters)
        };
        for waker in waiters.into_values() {
            waker.wake();
        }
    }
    pub fn wait(&self) -> FinishWait<'_> {
        FinishWait {
            event: self,
            slot: None,
        }
    }
}
pub struct FinishWait<'a> {
    event: &'a FinishEvent,
    slot: Option<(u64, u64)>,
}
impl Future for FinishWait<'_> {
    type Output = bool;
    fn poll(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<bool> {
        let this = self.get_mut();
        let mut state = this.event.state.lock().unwrap();
        if state.set
            || this
                .slot
                .is_some_and(|(_, generation)| generation != state.generation)
        {
            return Poll::Ready(true);
        }
        let (id, _) = *this.slot.get_or_insert_with(|| {
            let id = state.next_id;
            state.next_id = state.next_id.wrapping_add(1);
            (id, state.generation)
        });
        state.waiters.insert(id, cx.waker().clone());
        Poll::Pending
    }
}
impl Drop for FinishWait<'_> {
    fn drop(&mut self) {
        if let Some((id, _)) = self.slot {
            self.event.state.lock().unwrap().waiters.swap_remove(&id);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn publishes_completion_from_a_worker_thread() {
        let runner: Arc<dyn CompletionLoop> = Arc::new(tokio::runtime::Handle::current());
        let event = Arc::new(FinishEvent::new());
        let signal = event.clone();
        std::thread::spawn(move || {
            runner.call_soon_threadsafe(Box::new(move || signal.set()));
        })
        .join()
        .unwrap();
        assert!(
            tokio::time::timeout(std::time::Duration::from_secs(2), event.wait())
                .await
                .unwrap()
        );
    }
    #[test]
    fn event_releases_registered_waiters_even_if_cleared_again() {
        let event = FinishEvent::new();
        let mut cx = Context::from_waker(Waker::noop());
        let mut a = Box::pin(event.wait());
        let mut b = Box::pin(event.wait());
        assert_eq!(a.as_mut().poll(&mut cx), Poll::Pending);
        assert_eq!(b.as_mut().poll(&mut cx), Poll::Pending);
        event.set();
        assert!(event.is_set());
        assert_eq!(
            Box::pin(event.wait()).as_mut().poll(&mut cx),
            Poll::Ready(true)
        );
        event.clear();
        assert_eq!(a.as_mut().poll(&mut cx), Poll::Ready(true));
        assert_eq!(b.as_mut().poll(&mut cx), Poll::Ready(true));
        assert_eq!(Box::pin(event.wait()).as_mut().poll(&mut cx), Poll::Pending);
        assert!(event.state.lock().unwrap().waiters.is_empty());
    }
}
