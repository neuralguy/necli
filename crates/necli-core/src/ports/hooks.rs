use crate::models::primitives::JsonMap;
use std::path::Path;

/// Defines execution of named hooks
pub trait HookPort: Send + Sync {
    /// Runs a hook for an event
    fn run(&self, event: &str, payload: JsonMap, working_directory: &Path) -> JsonMap;
}
