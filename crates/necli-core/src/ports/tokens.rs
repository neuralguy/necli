/// Count text without exposing tokenizer implementations
pub trait TokenCounter: Send + Sync {
    /// Return the token count for text and an optional model
    /// Defaults: model=''
    fn count(&self, text: &str, model: &str) -> i64;
}
