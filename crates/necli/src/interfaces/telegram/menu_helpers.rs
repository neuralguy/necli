use futures::future::BoxFuture;
use serde_json::Value;
use unicode_casefold::UnicodeCaseFold;

pub fn clamp_page(page: i64, total_pages: usize) -> usize {
    (page.max(0) as usize).min(total_pages.saturating_sub(1))
}
pub fn filter_entries<T>(
    entries: Vec<T>,
    query: &str,
    haystack_of: impl Fn(&T) -> String,
) -> Vec<T> {
    let folded = query.case_fold().collect::<String>();
    let tokens = folded.split_whitespace().collect::<Vec<_>>();
    if tokens.is_empty() {
        return entries;
    }
    entries
        .into_iter()
        .filter(|item| {
            let haystack = haystack_of(item).as_str().case_fold().collect::<String>();
            tokens.iter().all(|token| haystack.contains(token))
        })
        .collect()
}
pub trait InlineMenuBridge: Send + Sync {
    fn send_immediate<'a>(
        &'a self,
        text: &'a str,
        reply_markup: Value,
    ) -> BoxFuture<'a, Result<(), String>>;
    fn edit_inline_message<'a>(
        &'a self,
        callback_query: &'a Value,
        text: &'a str,
        reply_markup: Value,
    ) -> BoxFuture<'a, Result<(), String>>;
}
pub async fn show_inline_menu(
    bridge: &dyn InlineMenuBridge,
    cb: Option<&Value>,
    text: &str,
    reply_markup: Value,
) -> Result<(), String> {
    match cb {
        Some(query) => bridge.edit_inline_message(query, text, reply_markup).await,
        None => bridge.send_immediate(text, reply_markup).await,
    }
}
