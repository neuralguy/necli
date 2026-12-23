use crate::core::ports::cancellation::{
    CancellationSource, CancellationSourceFactory, CancellationTask, SubagentControlPort,
};
use parking_lot::Mutex;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

type CancelCallback = Arc<dyn Fn(bool) + Send + Sync>;

// Workers are visible to the UI before their abort handles are bound. A cancel
// request is terminal, even if it races with registration or arrives first.
enum Cancellation {
    Unbound,
    Bound(CancelCallback),
    Requested,
}

pub struct SubagentControl {
    pub cancel_scope: Arc<dyn CancellationSource>,
    cancellation: Mutex<Cancellation>,
    on_cancel: Option<Arc<dyn Fn() + Send + Sync>>,
    in_tool_thread: AtomicBool,
}

impl SubagentControl {
    pub fn new(
        cancellation_factory: &dyn CancellationSourceFactory,
        on_cancel: Option<Arc<dyn Fn() + Send + Sync>>,
    ) -> Self {
        Self {
            cancel_scope: cancellation_factory.call(),
            cancellation: Mutex::new(Cancellation::Unbound),
            on_cancel,
            in_tool_thread: false.into(),
        }
    }
}

impl SubagentControlPort for SubagentControl {
    fn cancel_scope(&self) -> Arc<dyn CancellationSource> {
        self.cancel_scope.clone()
    }
    fn cancel_requested(&self) -> bool {
        matches!(*self.cancellation.lock(), Cancellation::Requested)
    }
    fn in_tool_thread(&self) -> bool {
        self.in_tool_thread.load(Ordering::Acquire)
    }
    fn bind_task(&self, task: Option<Arc<dyn CancellationTask>>) {
        self.bind_cancel(
            task.map(|handle| Arc::new(move |_: bool| handle.cancel()) as CancelCallback),
        );
    }
    fn bind_cancel(&self, callback: Option<CancelCallback>) {
        let mut state = self.cancellation.lock();
        if matches!(*state, Cancellation::Requested) {
            drop(state);
            if let Some(callback) = callback {
                callback(self.in_tool_thread());
            }
        } else {
            let next = callback.map_or(Cancellation::Unbound, Cancellation::Bound);
            let previous = std::mem::replace(&mut *state, next);
            // A user-supplied callback can own values with reentrant destructors.
            drop(state);
            drop(previous);
        }
    }
    fn set_in_tool_thread(&self, in_tool_thread: bool) {
        self.in_tool_thread.store(in_tool_thread, Ordering::Release);
    }
    fn request_cancel(&self) -> bool {
        let previous = std::mem::replace(&mut *self.cancellation.lock(), Cancellation::Requested);
        if matches!(previous, Cancellation::Requested) {
            return false;
        }
        if let Some(callback) = &self.on_cancel {
            callback();
        }
        self.cancel_scope.cancel();
        if let Cancellation::Bound(callback) = previous {
            callback(self.in_tool_thread());
        }
        true
    }
}
