use super::super::definitions::contracts::{CommandUi, FollowupAction, MenuItem};
use super::{
    display::{full_blocks_interactive, patch_diff_interactive},
    lang::lang_interactive,
    lsp::lsp_interactive,
    mcp::mcp_interactive,
    notifications::toggle_notifications,
    params::params_interactive,
    prompt::prompt_interactive,
    statusline::statusline_interactive,
    themes::themes_interactive,
};
use crate::{
    application::{frontend::runtime::FrontendRuntimeService, tools::service::ToolService},
    core::ports::{
        frontend_settings::{DisplaySettings, DEFAULT_DIFF_MODE},
        settings::SettingsPort,
        user_prompts::UserPromptRepository,
    },
    localization::Localization,
    notifications::{notifications_enabled, DesktopNotifications},
};
use necli_application::integrations::service::IntegrationRuntime;
use necli_infra::configuration::ConfiguredIntegrationService;
use std::{collections::BTreeMap, sync::Arc};

pub fn minimal_mode_enabled(settings: &dyn SettingsPort) -> bool {
    settings.get("display_minimal", serde_json::Value::Null) == true
}

fn infographics_enabled(settings: &dyn SettingsPort) -> bool {
    settings.get("infographic.prompt_enabled", serde_json::Value::Null) == true
}

pub fn response_format_hint(settings: &dyn SettingsPort) -> Option<&'static str> {
    infographics_enabled(settings).then_some(crate::resources::prompts::STATIC_REPORTS)
}

pub struct MenuDependencies<R> {
    pub settings: Arc<dyn SettingsPort>,
    pub runtime: Arc<FrontendRuntimeService>,
    pub display: Arc<dyn DisplaySettings>,
    pub tools: Arc<ToolService>,
    pub integrations: Arc<ConfiguredIntegrationService<R>>,
    pub user_prompts: Arc<dyn UserPromptRepository>,
    pub providers: Arc<crate::application::providers::service::ProviderService>,
    pub notification: Arc<DesktopNotifications>,
    pub extensions: BTreeMap<String, FollowupAction>,
}
impl<R> MenuDependencies<R> {
    fn tr(&self, key: &str) -> String {
        Localization::new(self.settings.as_ref())
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    }
}

pub async fn open_action<R: IntegrationRuntime<Error = String> + Send + 'static>(
    action: &str,
    deps: &MenuDependencies<R>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let settings = deps.settings.as_ref();
    match action {
        "params" => params_interactive(deps.settings.clone(), deps.runtime.as_ref(), ui).await,
        "prompts" => prompt_interactive(deps.settings.clone(), deps.user_prompts.clone(), ui).await,
        "lang" => lang_interactive(ui, &Localization::new(settings)).await,
        "lsp" => lsp_interactive(deps.integrations.clone(), settings, ui).await,
        "mcp" => mcp_interactive(deps.integrations.clone(), settings, ui).await,
        "notifications" => toggle_notifications(settings, deps.notification.as_ref()),
        "display_blocks" => {
            full_blocks_interactive(settings, deps.display.as_ref(), deps.tools.as_ref(), ui).await
        }
        "patch_diff" => patch_diff_interactive(settings, ui).await,
        "infographics" => settings.set_value(
            "infographic.prompt_enabled",
            (!infographics_enabled(settings)).into(),
        ),
        "display_minimal" => {
            settings.set_value("display_minimal", (!minimal_mode_enabled(settings)).into())
        }
        "themes" => themes_interactive(settings, ui).await,
        "statusline" => statusline_interactive(deps.settings.clone(), ui).await,
        "keybinds" => ui.keybinds(deps.settings.clone()).await,
        action => {
            if let Some(extension) = deps.extensions.get(action) {
                extension(action.into()).await
            } else {
                Err(format!("Unknown configuration section: {action}"))
            }
        }
    }
}

pub async fn settings_interactive<R: IntegrationRuntime<Error = String> + Send + 'static>(
    action: &str,
    deps: &MenuDependencies<R>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    if action != "ui" {
        return open_action(action, deps, ui).await;
    }
    let entries = [
        ("themes", "themes.title", "help.themes"),
        ("notifications", "notifications.title", "help.notifications"),
        ("display_blocks", "display.title", "display.hint"),
        (
            "patch_diff",
            "display.patch_diff",
            "display.patch_diff_hint",
        ),
        (
            "infographics",
            "display.infographics",
            "display.infographics_hint",
        ),
        ("display_minimal", "display.minimal", "display.minimal_hint"),
    ];
    let mut cursor = 0;
    loop {
        let mut items = entries
            .iter()
            .map(|(_, label, hint)| MenuItem {
                label: deps.tr(label),
                hint: deps.tr(hint),
                ..Default::default()
            })
            .collect::<Vec<_>>();
        items[1].value = deps.tr(if notifications_enabled(deps.settings.as_ref()) {
            "notifications.on"
        } else {
            "notifications.off"
        });
        items[3].value = deps.tr(
            if deps
                .settings
                .get("diff.mode", DEFAULT_DIFF_MODE.into())
                .as_str()
                == Some("inline")
            {
                "display.diff_inline"
            } else {
                "display.diff_side_by_side"
            },
        );
        items[4].value = deps.tr(if infographics_enabled(deps.settings.as_ref()) {
            "display.infographics_on"
        } else {
            "display.infographics_off"
        });
        items[5].value = deps.tr(if minimal_mode_enabled(deps.settings.as_ref()) {
            "display.minimal_on"
        } else {
            "display.minimal_off"
        });
        let Some(choice) = ui
            .choose_compact(deps.tr("ui.title"), String::new(), items, cursor, false)
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        let Some((action, _, _)) = entries.get(choice) else {
            return Ok(());
        };
        if let Err(error) = open_action(action, deps, ui).await {
            super::_style::menu_error(ui, deps.settings.as_ref(), error).await;
        }
    }
}
