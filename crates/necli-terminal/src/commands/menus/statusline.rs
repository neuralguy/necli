use crate::{
    core::ports::settings::SettingsPort,
    ui::{configuration::legacy_read::use_ui_settings, formatting::progress_bar},
};
pub use necli_presentation::commands::menus::statusline::statusline_interactive;
use std::sync::Arc;

pub fn build_status_preview(settings: Arc<dyn SettingsPort>) -> String {
    let bars =
        use_ui_settings(settings.clone(), || progress_bar(32000, 128000, None)).unwrap_or_default();
    necli_presentation::commands::menus::statusline::build_status_preview(settings.as_ref(), &bars)
}
