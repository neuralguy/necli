use crate::models::events::AgentEvent;
use std::sync::Arc;

/// Defines the synchronous boundary for agent event delivery
pub trait EventSink: Send + Sync {
    /// Delivers one event
    fn emit(&self, event: &AgentEvent);
}

/// Discard events when no presentation is configured.
#[derive(Default, Debug, Clone, Copy)]
pub struct NullEventSink;
impl EventSink for NullEventSink {
    fn emit(&self, _event: &AgentEvent) {}
}

#[derive(Clone, Default)]
pub struct CompositeEventSink {
    pub sinks: Vec<Arc<dyn EventSink>>,
}
impl CompositeEventSink {
    pub fn new(sinks: Vec<Arc<dyn EventSink>>) -> Self {
        Self { sinks }
    }
}
impl EventSink for CompositeEventSink {
    fn emit(&self, event: &AgentEvent) {
        for sink in &self.sinks {
            sink.emit(event);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::agent_events::StatusRefreshRequested;
    use std::sync::Mutex;
    struct Recorder(usize, Arc<Mutex<Vec<usize>>>);
    impl EventSink for Recorder {
        fn emit(&self, event: &AgentEvent) {
            assert!(matches!(event, AgentEvent::StatusRefreshRequested(_)));
            self.1.lock().unwrap().push(self.0);
        }
    }
    #[test]
    fn forwards_same_event_in_registration_order() {
        let log = Arc::new(Mutex::new(Vec::new()));
        let sinks = CompositeEventSink::new(vec![
            Arc::new(Recorder(2, log.clone())),
            Arc::new(NullEventSink),
            Arc::new(Recorder(1, log.clone())),
        ]);
        sinks.emit(&StatusRefreshRequested::default().into());
        assert_eq!(*log.lock().unwrap(), vec![2, 1]);
    }
}
