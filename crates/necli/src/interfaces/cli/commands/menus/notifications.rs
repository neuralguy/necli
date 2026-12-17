use crate::{
    core::ports::settings::SettingsPort,
    interfaces::cli::ui::notifications::{notifications_enabled, DesktopNotifications},
};

pub fn toggle_notifications(
    settings: &dyn SettingsPort,
    notifications: &DesktopNotifications,
) -> Result<(), String> {
    let enabled = !notifications_enabled(settings);
    settings.set_value("notifications_enabled", enabled.into())?;
    if enabled {
        notifications.notify_test();
    }
    Ok(())
}
