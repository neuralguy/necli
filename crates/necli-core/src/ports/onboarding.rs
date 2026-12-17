use crate::models::primitives::JsonMap;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

/// Provide initial setup widgets before the interactive Shell exists.
pub trait OnboardingUi: Send + Sync {
    /// Interactive startup needs a console; injected UIs can work without one.
    fn available(&self) -> bool {
        true
    }
    /// Present the progress panel separately from the step's selection list.
    fn show_hero(&self, _panel: &str) -> Result<(), String> {
        Ok(())
    }
    /// Return to a clean surface after the user applies or cancels setup.
    fn clear(&self) -> Result<(), String> {
        Ok(())
    }
    /// Return the selected list item or None on cancellation
    /// Defaults: current=0, title=''
    fn select_menu<'a>(
        &'a self,
        items: Vec<JsonMap>,
        current: i64,
        title: &'a str,
    ) -> Pin<Box<dyn Future<Output = Option<i64>> + Send + 'a>>;
    /// Return the selected panel item or None on cancellation
    /// Defaults: initial_selected=0
    fn panel_menu<'a>(
        &'a self,
        render_fn: Arc<dyn Fn(i64) -> String + Send + Sync>,
        hint_text: &'a str,
        total: i64,
        background_fn: Arc<dyn Fn(i64) -> String + Send + Sync>,
        initial_selected: i64,
    ) -> Pin<Box<dyn Future<Output = Option<i64>> + Send + 'a>>;
}
