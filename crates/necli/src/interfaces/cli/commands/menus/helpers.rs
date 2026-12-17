//! Explicit routes for helper tasks, image analysis, transcription and decisions.
use super::{super::definitions::contracts::MenuItem, api::ProviderMenu};
use crate::{
    application::model_routes::ModelRouteResolver,
    core::{
        model_mapper::truthy, models::providers::ModelConfigurationView,
        ports::decisions::SUBQ_API_KEY_SETTING,
    },
    interfaces::{
        cli::ui::{
            menu::{ModelMenuOptions, ModelSelector},
            overlays::{symbol, CardDecoration, CardDetails},
            provider_usage::format_provider_usage,
        },
        shared::settings_catalog::HELPER_ACTIONS,
    },
};
type Result<T = ()> = std::result::Result<T, String>;

fn resolver(menu: &ProviderMenu) -> ModelRouteResolver {
    ModelRouteResolver::from_service(menu.settings.clone(), menu.providers.clone())
}
pub fn _available_models(
    menu: &ProviderMenu,
) -> Result<(Vec<ModelConfigurationView>, Vec<String>, Vec<String>)> {
    let active = menu.setting("active_api", "");
    let service = &menu.providers;
    let views = service.list_providers();
    let mut ordered = vec![];
    if !active.is_empty() {
        if let Some(p) = service.get_provider(&active) {
            ordered.push(p)
        }
    }
    ordered.extend(
        views
            .into_iter()
            .filter(|p| p.descriptor.id != active && p.enabled),
    );
    let mut models = vec![];
    let mut providers = vec![];
    let mut labels = vec![];
    let separator = menu.setting("symbols.separator", " · ");
    for provider in ordered {
        let mut label = provider.descriptor.name;
        let usage = service.usage(&provider.descriptor.id);
        if provider.descriptor.capabilities.usage_reporting {
            label.push_str(&separator);
            label.push_str(&format_provider_usage(Some(&usage.values))?);
        } else if let Some(balance) = usage
            .values
            .get("balance")
            .filter(|v| truthy(v))
            .and_then(|v| v.as_f64())
        {
            label.push_str(&format!("{separator}{balance:.2}$"));
        }
        for model in provider.models {
            models.push(model);
            providers.push(provider.descriptor.id.clone());
            labels.push(label.clone());
        }
    }
    Ok((models, providers, labels))
}
pub async fn _choose_route(kind: &str, menu: &ProviderMenu) -> Result {
    let (models, providers, labels) = _available_models(menu)?;
    if models.is_empty() {
        return Ok(());
    }
    let current = menu.setting(&format!("{kind}_model"), "");
    let options = ModelMenuOptions {
        current_id: current,
        title: menu.t(&format!("helpers.{kind}_title")),
        group_labels: Some(labels),
        ..Default::default()
    };
    let selector = ModelSelector::new(menu.settings.clone(), models.clone(), options)?;
    if let Some(i) = menu
        .ui
        .choose_models(selector)
        .await
        .filter(|i| *i < models.len())
    {
        resolver(menu).set_route(kind, &providers[i], &models[i].model_id)?;
    }
    Ok(())
}

async fn choose_action_card(
    menu: &ProviderMenu,
    title: String,
    mut items: Vec<MenuItem>,
    active: usize,
) -> Option<usize> {
    let mut details = CardDetails::default();
    details
        .decorations
        .resize(items.len(), CardDecoration::default());
    if let Some(item) = items.get_mut(active) {
        item.value = symbol(menu.settings.as_ref(), "menu_icons.back", "◄");
        details.decorations[active].badge_role = "success";
    }
    // The active marker is independent of the initially highlighted option.
    super::_style::list_card(menu.ui.as_ref(), title, items, 0, details, false).await
}

pub async fn _choose_image_mode(menu: &ProviderMenu) -> Result {
    let current = resolver(menu).image_mode();
    let items = vec![
        menu.item("helpers.image_fallback", "helpers.image_fallback_hint", ""),
        menu.item("helpers.image_all", "helpers.image_all_hint", ""),
    ];
    if let Some(choice) = choose_action_card(
        menu,
        menu.t("helpers.image_mode"),
        items,
        usize::from(current == "all"),
    )
    .await
    {
        menu.settings
            .set_value("image_model_mode", ["fallback", "all"][choice].into())?;
    }
    Ok(())
}
pub async fn _choose_action_route(action: &str, menu: &ProviderMenu) -> Result {
    let helper = resolver(menu).action_uses_helper(action);
    let items = vec![
        menu.item("helpers.use_agent", "helpers.use_agent_hint", ""),
        menu.item("helpers.use_helper", "helpers.use_helper_hint", ""),
    ];
    if let Some(i) = choose_action_card(
        menu,
        menu.t(&format!("helpers.action_{action}")),
        items,
        usize::from(helper),
    )
    .await
    {
        menu.settings
            .set_value(&format!("helper_{action}"), (i == 1).into())?;
    }
    Ok(())
}

pub async fn helpers_interactive(menu: &ProviderMenu) -> Result {
    let mut cursor = 0;
    loop {
        let resolver = resolver(menu);
        let tone = |accent| CardDecoration {
            badge_role: if accent { "accent" } else { "dim_text" },
            ..Default::default()
        };
        let mut decorations = vec![
            tone(!resolver.route_label("helper").is_empty()),
            tone(!resolver.route_label("image").is_empty()),
            tone(true),
        ];
        let label = |kind: &str| {
            let name = resolver.route_label(kind);
            if name.is_empty() {
                menu.t("helpers.not_selected")
            } else {
                name
            }
        };
        let mode = resolver.image_mode();
        let mut items = vec![
            menu.item(
                "helpers.helper_model",
                "helpers.helper_hint",
                label("helper"),
            ),
            menu.item("helpers.image_model", "helpers.image_hint", label("image")),
            menu.item(
                "helpers.image_mode",
                &format!("helpers.image_{mode}_hint"),
                menu.t(&format!("helpers.image_{mode}")),
            ),
        ];
        for action in HELPER_ACTIONS {
            let using_helper = resolver.action_uses_helper(action);
            decorations.push(tone(using_helper));
            let badge = menu.t(if using_helper {
                "helpers.helper_short"
            } else {
                "helpers.agent_short"
            });
            items.push(menu.item(
                &format!("helpers.action_{action}"),
                &format!("helpers.action_{action}_hint"),
                badge,
            ));
        }
        let credential_start = items.len();
        let credentials = [
            ("transcription", "groq_transcription_api_key"),
            ("subq", SUBQ_API_KEY_SETTING),
        ];
        for (name, key) in credentials {
            let status = if menu.setting(key, "").is_empty() {
                "helpers.api_key_unset"
            } else {
                "helpers.api_key_configured"
            };
            items.push(menu.item(
                &format!("helpers.{name}"),
                &format!("helpers.{name}_hint"),
                menu.t(status),
            ));
        }
        let count = items.len();
        let details = CardDetails {
            facts: vec![menu.t("helpers.description")],
            decorations,
            ..Default::default()
        };
        let Some(choice) = menu
            .ui
            .detailed_card(
                menu.t("helpers.title"),
                String::new(),
                items,
                cursor,
                details,
            )
            .await
            .filter(|i| *i < count)
        else {
            return Ok(());
        };
        cursor = choice;
        match choice {
            0 => _choose_route("helper", menu).await?,
            1 => _choose_route("image", menu).await?,
            2 => _choose_image_mode(menu).await?,
            i if i >= credential_start => {
                let (name, key) = credentials[i - credential_start];
                if let Some(raw) = menu
                    .ui
                    .ask_secret(menu.t(&format!("helpers.{name}_key")))
                    .await
                {
                    let value = raw.trim();
                    if !value.is_empty() {
                        menu.settings.set_value(
                            key,
                            if value.eq_ignore_ascii_case("off") {
                                ""
                            } else {
                                value
                            }
                            .into(),
                        )?
                    }
                }
            }
            _ => _choose_action_route(HELPER_ACTIONS[choice - 3], menu).await?,
        }
    }
}
