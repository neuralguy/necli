use crate::models::primitives::JsonMap;

/// Drop the guard to leave a diagnostic context or finish a timing span.
pub trait DiagnosticGuard {}
impl<T> DiagnosticGuard for T {}

/// Records diagnostics without coupling callers to a logging backend
pub trait DiagnosticSink: Send + Sync {
    /// Records one diagnostic event
    fn record(&self, level: &str, event_name: &str, message: &str, values: &JsonMap);
    /// Measures one diagnostic operation
    fn span(&self, event_name: &str, values: &JsonMap) -> Box<dyn DiagnosticGuard + '_>;
    /// Restores backend correlation state when the diagnostics scope exits
    fn scope(&self) -> Box<dyn DiagnosticGuard + '_>;
    /// Binds correlation values to the current execution context
    fn correlate(&self, values: &JsonMap);
    /// Records one API transcript entry
    fn transcript(&self, role: &str, payload: &str, values: &JsonMap);
}
