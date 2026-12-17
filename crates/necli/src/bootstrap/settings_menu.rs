use crate::interfaces::cli::commands::{
    definitions::contracts::{CommandUi, FollowupAction},
    menus::settings::{settings_interactive, MenuDependencies},
};
use std::sync::Arc;

pub fn bind_settings_menu(
    dependencies: Arc<MenuDependencies>,
    ui: Arc<dyn CommandUi>,
) -> FollowupAction {
    Arc::new(move |action| {
        let deps = dependencies.clone();
        let ui = ui.clone();
        Box::pin(async move { settings_interactive(&action, deps.as_ref(), ui.as_ref()).await })
    })
}
