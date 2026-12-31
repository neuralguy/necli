use super::{
    definitions::contracts::{CommandUi, FollowupAction, MenuAction, SlashResult},
    menus::{
        api::{api_interactive, api_sync_models, ProviderMenu},
        autoprune::autoprune_interactive,
        helpers::helpers_interactive,
        permissions::permissions_interactive,
        routers::routers_interactive,
        settings::{settings_interactive, MenuDependencies},
        tools::tools_interactive,
    },
};
use crate::core::ports::{diagnostics::DiagnosticSink, frontend_settings::PermissionSettings};
use necli_application::integrations::service::IntegrationRuntime;
use std::sync::Arc;

pub fn bind_settings_menu<R: IntegrationRuntime<Error = String> + Send + 'static>(
    dependencies: Arc<MenuDependencies<R>>,
    ui: Arc<dyn CommandUi>,
) -> FollowupAction {
    Arc::new(move |action| {
        let deps = dependencies.clone();
        let ui = ui.clone();
        Box::pin(async move { settings_interactive(&action, deps.as_ref(), ui.as_ref()).await })
    })
}

pub fn bind_command_menus<R: IntegrationRuntime<Error = String> + Send + 'static>(
    settings_menu: Arc<MenuDependencies<R>>,
    menu_ui: Arc<dyn CommandUi>,
    permissions: Arc<dyn PermissionSettings>,
    diagnostics: Arc<dyn DiagnosticSink>,
) -> (FollowupAction, MenuAction) {
    let settings_action = bind_settings_menu(settings_menu.clone(), menu_ui.clone());
    let menu_action: MenuAction = Arc::new(move |name, rest| {
        let deps = settings_menu.clone();
        let ui = menu_ui.clone();
        let permissions = permissions.clone();
        let diagnostics = diagnostics.clone();
        Box::pin(async move {
            let settings = deps.settings.clone();
            let provider_menu = || {
                ProviderMenu::new(
                    deps.providers.clone(),
                    deps.runtime.clone(),
                    settings.clone(),
                    ui.clone(),
                )
            };
            match name.as_str() {
                "autoprune" => {
                    autoprune_interactive(settings, diagnostics.as_ref(), ui.as_ref()).await?
                }
                "tools" => {
                    tools_interactive(deps.tools.as_ref(), settings.as_ref(), ui.as_ref()).await?
                }
                "permissions" => {
                    permissions_interactive(
                        permissions.as_ref(),
                        deps.tools.as_ref(),
                        settings.as_ref(),
                        ui.as_ref(),
                    )
                    .await?
                }
                "api" => return api_interactive(&provider_menu()).await,
                "api_sync_models" => {
                    let id = (!rest.trim().is_empty()).then(|| rest.trim());
                    api_sync_models(id, &provider_menu()).await?;
                }
                "routers" => routers_interactive(&provider_menu()).await?,
                "helpers" => helpers_interactive(&provider_menu()).await?,
                _ => return Err(format!("Menu is not yet available: {name}")),
            }
            Ok(SlashResult::default())
        })
    });
    let helper_menu = menu_action.clone();
    let settings_action: FollowupAction = Arc::new(move |section| {
        if section == "helpers" {
            let open = helper_menu.clone();
            Box::pin(async move { open(section, String::new()).await.map(|_| ()) })
        } else {
            settings_action(section)
        }
    });
    (settings_action, menu_action)
}
