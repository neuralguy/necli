use crate::{
    core::ports::settings::SettingsPort,
    interfaces::cli::commands::definitions::contracts::CommandUi,
};
use parking_lot::Mutex;
use std::{sync::Arc, time::Duration};
use tokio::{task::JoinHandle, time::Instant};

/// Each task owns its ticker and display row, so overlapping work does not
/// overwrite another operation's elapsed time or completion status.
pub struct TaskIndicator {
    key: String,
    title: String,
    status: Arc<Mutex<String>>,
    start: Instant,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
    ticker: Option<JoinHandle<()>>,
}
impl TaskIndicator {
    pub fn new(
        key: impl Into<String>,
        title: impl Into<String>,
        settings: Arc<dyn SettingsPort>,
        ui: Arc<dyn CommandUi>,
    ) -> Self {
        Self {
            key: key.into(),
            title: title.into(),
            status: Default::default(),
            start: Instant::now(),
            settings,
            ui,
            ticker: None,
        }
    }
    fn format(settings: &dyn SettingsPort, title: &str, status: &str, elapsed: u64) -> String {
        let icon = settings.get("activity_icons.working", "⋯".into());
        let separator = settings.get("symbols.separator", " · ".into());
        let elapsed = format!("{elapsed}s");
        let mut parts = vec![title];
        if !status.is_empty() {
            parts.push(status);
        }
        parts.push(&elapsed);
        format!(
            "{} {}",
            icon.as_str().unwrap_or("⋯"),
            parts.join(separator.as_str().unwrap_or(" · "))
        )
    }
    fn render(&self) {
        let text = Self::format(
            self.settings.as_ref(),
            &self.title,
            &self.status.lock(),
            self.start.elapsed().as_secs(),
        );
        self.ui.dynamic_line(&self.key, Some(text));
    }
    pub fn start(&mut self) {
        self.render();
        if self.ticker.as_ref().is_some_and(|task| !task.is_finished()) {
            return;
        }
        let (ui, settings, status) = (self.ui.clone(), self.settings.clone(), self.status.clone());
        let (key, title, start) = (self.key.clone(), self.title.clone(), self.start);
        self.ticker = Some(tokio::spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(1)).await;
                let text = Self::format(
                    settings.as_ref(),
                    &title,
                    &status.lock(),
                    start.elapsed().as_secs(),
                );
                ui.dynamic_line(&key, Some(text));
            }
        }));
    }
    pub fn update(&mut self, status: &str) {
        if self.ticker.as_ref().is_none_or(|task| task.is_finished()) {
            self.start();
        }
        if !status.is_empty() {
            *self.status.lock() = status.into();
        }
        self.render();
    }
    pub fn finish(&mut self) {
        if let Some(task) = self.ticker.take() {
            task.abort();
        }
        self.ui.dynamic_line(&self.key, None);
    }
}
impl Drop for TaskIndicator {
    fn drop(&mut self) {
        if self.ticker.is_some() {
            self.finish();
        }
    }
}
