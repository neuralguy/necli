//! Direct terminal selectors, available before the live shell starts.
use super::{
    configuration::legacy_read::{current_ui_settings, use_ui_settings},
    menu::{_panel_menu_direct, select_menu},
};
use crate::core::{models::primitives::JsonMap, ports::onboarding::OnboardingUi};
use futures::future::BoxFuture;
use std::{
    io::{self, IsTerminal, Write},
    sync::Arc,
};
pub struct DirectOnboardingUi;

async fn direct_selection(
    select: impl FnOnce(&dyn Fn() -> bool) -> io::Result<Option<i64>> + Send + 'static,
) -> Option<i64> {
    let settings = current_ui_settings();
    let (active, closed) = tokio::sync::oneshot::channel::<()>();
    let task = tokio::task::spawn_blocking(move || {
        use_ui_settings(settings, || select(&|| active.is_closed()))
    });
    let result = task.await;
    drop(closed);
    result.ok()?.ok()?
}
impl OnboardingUi for DirectOnboardingUi {
    fn available(&self) -> bool {
        io::stdin().is_terminal() && io::stdout().is_terminal()
    }
    fn show_hero(&self, panel: &str) -> Result<(), String> {
        if self.available() {
            self.clear()?;
            let mut output = io::stdout().lock();
            write!(output, "{panel}\n\n")
                .and_then(|_| output.flush())
                .map_err(|e| e.to_string())?;
        }
        Ok(())
    }
    fn clear(&self) -> Result<(), String> {
        if self.available() {
            let mut output = io::stdout().lock();
            write!(output, "\x1b[2J\x1b[H")
                .and_then(|_| output.flush())
                .map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    fn select_menu<'a>(
        &'a self,
        items: Vec<JsonMap>,
        current: i64,
        title: &'a str,
    ) -> BoxFuture<'a, Option<i64>> {
        let title = title.to_string();
        Box::pin(direct_selection(move |cancelled| {
            select_menu(&items, current, &title, false, false, cancelled)
        }))
    }
    fn panel_menu<'a>(
        &'a self,
        render_fn: Arc<dyn Fn(i64) -> String + Send + Sync>,
        hint_text: &'a str,
        total: i64,
        background_fn: Arc<dyn Fn(i64) -> String + Send + Sync>,
        initial_selected: i64,
    ) -> BoxFuture<'a, Option<i64>> {
        let hint = hint_text.to_string();
        Box::pin(direct_selection(move |cancelled| {
            _panel_menu_direct(
                &*render_fn,
                &hint,
                total,
                initial_selected,
                &*background_fn,
                cancelled,
            )
        }))
    }
}
