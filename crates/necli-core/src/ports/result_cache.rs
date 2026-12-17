/// Store and retrieve full tool output for one run
pub trait ResultCachePort: Send + Sync {
    /// Release owned result storage
    fn close(&self);
    /// Store text and return its result identifier
    fn store(&self, text: &str) -> String;
    /// Retrieve text or report an unknown identifier
    fn get(&self, result_id: &str) -> Option<String>;
}
