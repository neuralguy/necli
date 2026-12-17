use super::tokens::count_tokens;
use crate::core::ports::tokens::TokenCounter;

#[derive(Clone, Copy, Debug, Default)]
pub struct LocalTokenCounter;

impl TokenCounter for LocalTokenCounter {
    fn count(&self, text: &str, model: &str) -> i64 {
        count_tokens(text, model)
    }
}
