//! Provider routing: membership, order, timeout and selection mode.
use super::{
    super::definitions::contracts::MenuItem,
    api::{field, general, ProviderMenu},
};
use crate::{
    core::models::{primitives::JsonMap, providers::ModelConfigurationView},
    interfaces::cli::ui::{
        overlays::{CardDecoration, CardDetails},
        provider_usage::format_provider_usage,
    },
};
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashSet};

type Result<T = ()> = std::result::Result<T, String>;
pub type AvailableRoute = (Value, ModelConfigurationView, String);

pub fn _reload_routes(menu: &ProviderMenu) -> Result {
    menu.execute("", "reload", json!({}))?;
    menu.runtime.invalidate_model();
    Ok(())
}
pub fn _available_routes(menu: &ProviderMenu) -> Vec<AvailableRoute> {
    let mut rows = Vec::new();
    for provider in menu.providers.list_providers() {
        if provider.descriptor.capabilities.composite || !provider.enabled {
            continue;
        }
        for model in provider.models {
            let route = json!({"provider_id":provider.descriptor.id,"model_id":model.model_id});
            rows.push((route, model, provider.descriptor.name.clone()));
        }
    }
    rows
}
fn labels(available: &[AvailableRoute]) -> Vec<MenuItem> {
    available
        .iter()
        .map(|(_, model, provider)| {
            MenuItem::label(format!(
                "{} · {provider} · {}",
                model.display_name, model.model_id
            ))
        })
        .collect()
}
fn key(route: &Value) -> (&str, &str) {
    (
        route["provider_id"].as_str().unwrap_or_default(),
        route["model_id"].as_str().unwrap_or_default(),
    )
}
pub async fn _pick_routes(menu: &ProviderMenu, selected: &[Value]) -> Option<Vec<Value>> {
    let available = _available_routes(menu);
    let existing = selected.iter().map(key).collect::<HashSet<_>>();
    let checked = available
        .iter()
        .enumerate()
        .filter_map(|(i, (r, _, _))| existing.contains(&key(r)).then_some(i))
        .collect::<BTreeSet<_>>();
    let (choice, checked) = menu
        .ui
        .choose_compact_marked(
            menu.t("routers.pick_models"),
            menu.t("routers.pick_hint"),
            labels(&available),
            0,
            available.len(),
            checked,
        )
        .await;
    choice?;
    let routes = available
        .into_iter()
        .enumerate()
        .filter_map(|(i, (route, _, _))| checked.contains(&i).then_some(route))
        .collect::<Vec<_>>();
    (!routes.is_empty()).then_some(routes)
}
pub fn _next_router_id(routers: &[JsonMap]) -> String {
    let used = routers
        .iter()
        .map(|router| field(router, "id"))
        .collect::<HashSet<_>>();
    let mut index = 1;
    while used.contains(format!("router-{index}").as_str()) {
        index += 1;
    }
    format!("router-{index}")
}
pub fn _route_title(route: &Value, menu: &ProviderMenu) -> Result<(String, String)> {
    let (provider_id, model_id) = key(route);
    let Some(provider) = menu.providers.get_provider(provider_id) else {
        return Ok((model_id.into(), menu.facts(&[provider_id, model_id])));
    };
    let title = provider
        .models
        .iter()
        .find(|m| m.model_id == model_id)
        .map_or(model_id, |m| m.display_name.as_str());
    let mut hint = menu.facts(&[&provider.descriptor.name, model_id]);
    if provider.descriptor.capabilities.usage_reporting && provider.authenticated {
        let usage = menu.providers.usage(provider_id);
        hint = menu.facts(&[&hint, &format_provider_usage(Some(&usage.values))?]);
    }
    Ok((title.into(), hint))
}
pub async fn _create_router(menu: &ProviderMenu) -> Result {
    let Some(name) = menu
        .ui
        .ask_text(format!("{}:", menu.t("routers.field_name")), None)
        .await
        .filter(|name| !name.trim().is_empty())
    else {
        return Ok(());
    };
    let Some(routes) = _pick_routes(menu, &[]).await else {
        return Ok(());
    };
    let id = _next_router_id(&menu.providers.routers());
    change(
        menu,
        &id,
        "router_save",
        json!({"name":name.trim(),"routes":routes}),
    )
}
fn change(menu: &ProviderMenu, id: &str, action: &str, values: Value) -> Result {
    menu.execute(id, action, values)?;
    _reload_routes(menu)
}
fn balance(menu: &ProviderMenu, id: &str) -> Result<String> {
    let amount = menu.execute(id, "router_balance", json!({}))?;
    let amount = amount.as_f64().ok_or("Router balance is not numeric")?;
    Ok(format!("{amount:.2}$"))
}

async fn number_setting(id: &str, setting: &str, label: &str, menu: &ProviderMenu) -> Result {
    let mut prompt = menu.t(&format!("routers.{label}_hint"));
    while let Some(input) = menu.ui.ask_text(prompt, None).await {
        let raw = input.trim();
        let value = match setting {
            "timeout_seconds" if raw.is_empty() => Some(Value::Null),
            "rounds" => raw.parse::<i64>().ok().map(Value::from),
            _ => raw.parse::<f64>().ok().filter(|v| v.is_finite()).map(|n| {
                if setting == "timeout_seconds" && n == 0. {
                    Value::Null
                } else {
                    json!(n)
                }
            }),
        };
        if let Some(value) = value {
            match menu.execute(id, "router_settings", json!({(setting):value})) {
                Ok(_) => return _reload_routes(menu),
                Err(error)
                    if !error.starts_with("Timeout must")
                        && !error.starts_with("Round count")
                        && !error.starts_with("Round delay") =>
                {
                    return Err(error)
                }
                Err(_) => {}
            }
        }
        prompt = menu.t(&format!("routers.{label}_invalid"));
    }
    Ok(())
}
pub async fn _router_detail(id: &str, menu: &ProviderMenu) -> Result {
    let mut cursor = 0;
    loop {
        let Some(router) = menu
            .providers
            .routers()
            .into_iter()
            .find(|r| field(r, "id") == id)
        else {
            return Ok(());
        };
        let name = field(&router, "name");
        let mode = field(&router, "mode");
        let routes = router
            .get("routes")
            .and_then(Value::as_array)
            .ok_or("Missing router routes")?;
        let mut items = vec![];
        for (index, route) in routes.iter().enumerate() {
            let (label, hint) = _route_title(route, menu)?;
            items.push(MenuItem {
                label: format!("{}. {label}", index + 1),
                value: hint,
                hint: String::new(),
            });
        }
        let mode_label = menu.t(&format!("routers.{mode}"));
        let timeout = router
            .get("timeout_seconds")
            .and_then(Value::as_f64)
            .map(|s| format!("{} s", general(s)))
            .unwrap_or_else(|| menu.t("routers.timeout_off"));
        items.extend([
            menu.item("routers.change_models", "routers.change_models_hint", ""),
            menu.item("routers.timeout", "", timeout),
            menu.item("routers.mode", "", mode_label.clone()),
            menu.item("routers.delete", "", ""),
        ]);
        if mode == "sequential" {
            let rounds = router.get("rounds").and_then(Value::as_i64).unwrap_or(1);
            let delay = router
                .get("round_delay_seconds")
                .and_then(Value::as_f64)
                .unwrap_or(0.);
            items.extend([
                menu.item("routers.rounds", "", rounds.to_string()),
                menu.item(
                    "routers.round_delay_seconds",
                    "",
                    format!("{} s", general(delay)),
                ),
            ]);
        }
        if mode == "automatic" {
            let decision = match router
                .get("decision_route")
                .filter(|value| !value.is_null())
            {
                Some(route) => _route_title(route, menu)?.0,
                None => menu.t("routers.use_helper"),
            };
            items.extend([
                menu.item("routers.decision_model", "", decision),
                menu.item("routers.routing_hint", "", field(&router, "routing_hint")),
            ]);
        }
        let status = format!("{}: {}", menu.t("routers.balance"), balance(menu, id)?);
        let facts = vec![mode_label, menu.t("routers.strength_order")];
        let mut decorations = vec![CardDecoration::default(); items.len()];
        decorations[routes.len()] = CardDecoration {
            icon: menu.setting("menu_icons.plan", ""),
            icon_role: "info",
            ..Default::default()
        };
        decorations[routes.len() + 3] = CardDecoration {
            icon: menu.setting("menu_icons.delete", ""),
            icon_role: "error",
            label_role: "error",
            ..Default::default()
        };
        let details = CardDetails {
            center_selection: false,
            status,
            status_role: "muted",
            facts,
            decorations,
        };
        let Some(choice) = menu
            .choose_card(name.into(), String::new(), items, cursor, details)
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        let count = routes.len();
        match choice.checked_sub(count) {
            Some(0) => {
                if let Some(mut selected) = _pick_routes(menu, routes).await {
                    // Keep surviving entries in the existing preference order;
                    // newly selected models follow in provider catalog order.
                    selected.sort_by_key(|r| {
                        routes
                            .iter()
                            .position(|old| key(old) == key(r))
                            .unwrap_or(count)
                    });
                    change(
                        menu,
                        id,
                        "router_save",
                        json!({"name":name,"routes":selected}),
                    )?;
                }
            }
            Some(3) => {
                if !menu
                    .confirm(menu.tr("routers.delete_q", json!({"name":name})))
                    .await
                {
                    continue;
                }
                menu.execute(id, "router_remove", json!({}))?;
                if menu.setting("active_api", "") == "routers"
                    && menu.setting("active_api_model", "") == id
                {
                    let (pid, mid) = routes.first().map(key).unwrap_or_default();
                    menu.settings.set_values(
                        json!({"active_api":pid,"active_api_model":mid})
                            .as_object()
                            .unwrap()
                            .clone(),
                    )?;
                }
                _reload_routes(menu)?;
                return Ok(());
            }
            Some(1) => number_setting(id, "timeout_seconds", "timeout", menu).await?,
            Some(2) => {
                let modes = ["sequential", "parallel", "automatic"];
                let current = modes.iter().position(|s| *s == mode).unwrap_or_default();
                let items = modes
                    .iter()
                    .map(|s| MenuItem::label(menu.t(&format!("routers.{s}"))))
                    .collect();
                if let Some(selected) = menu
                    .choose(menu.t("routers.mode"), String::new(), items, current)
                    .await
                {
                    change(menu, id, "router_settings", json!({"mode":modes[selected]}))?;
                }
            }
            Some(4 | 5) if mode == "sequential" => {
                let setting = if choice == count + 4 {
                    "rounds"
                } else {
                    "round_delay_seconds"
                };
                number_setting(id, setting, setting, menu).await?;
            }
            Some(4) => {
                let items = ["routers.use_helper", "routers.choose_decision_model"]
                    .map(|label| MenuItem::label(menu.t(label)))
                    .to_vec();
                let Some(selected) = menu
                    .choose(menu.t("routers.decision_model"), String::new(), items, 0)
                    .await
                else {
                    continue;
                };
                let decision = if selected == 1 {
                    let available = _available_routes(menu);
                    let Some(index) = menu
                        .choose(
                            menu.t("routers.decision_model"),
                            String::new(),
                            labels(&available),
                            0,
                        )
                        .await
                    else {
                        continue;
                    };
                    available[index].0.clone()
                } else {
                    Value::Null
                };
                change(
                    menu,
                    id,
                    "router_settings",
                    json!({"decision_route":decision}),
                )?;
            }
            Some(5) => {
                if let Some(mut hint) = menu
                    .ui
                    .ask_text(menu.t("routers.routing_hint_prompt"), None)
                    .await
                {
                    if hint.trim() == "-" {
                        hint.clear()
                    }
                    change(menu, id, "router_settings", json!({"routing_hint":hint}))?;
                }
            }
            None => {
                let mut actions = vec![
                    menu.item("routers.move_up", "", ""),
                    menu.item("routers.move_down", "", ""),
                ];
                if count > 1 {
                    actions.push(menu.item("routers.remove_model", "", ""))
                }
                let title = _route_title(&routes[choice], menu)?.0;
                let facts = menu.facts(&[
                    &menu.tr("routers.position", json!({"n":choice+1})),
                    &menu.tr("routers.total", json!({"n":count})),
                ]);
                match menu.choose(title, facts, actions, 0).await {
                    Some(a @ (0 | 1)) => change(
                        menu,
                        id,
                        "router_move",
                        json!({"index":choice,"offset":if a==0{-1}else{1}}),
                    )?,
                    Some(2) if count > 1 => {
                        let mut selected = routes.clone();
                        selected.remove(choice);
                        change(
                            menu,
                            id,
                            "router_save",
                            json!({"name":name,"routes":selected}),
                        )?;
                    }
                    _ => {}
                }
            }
            _ => return Ok(()),
        }
    }
}
pub async fn routers_interactive(menu: &ProviderMenu) -> Result {
    let mut cursor = 0;
    loop {
        let routers = menu.providers.routers();
        let mut items = Vec::with_capacity(routers.len() + 1);
        for router in &routers {
            items.push(MenuItem {
                label: field(router, "name").into(),
                value: balance(menu, field(router, "id"))?,
                hint: String::new(),
            });
        }
        items.push(menu.item("routers.create", "routers.create_hint", ""));
        let mut decorations = vec![CardDecoration::default(); routers.len()];
        decorations.push(CardDecoration {
            icon: "+".into(),
            icon_role: "accent",
            label_role: "accent",
            ..Default::default()
        });
        let Some(choice) = menu
            .choose_card(
                menu.t("routers.title"),
                String::new(),
                items,
                cursor,
                CardDetails {
                    decorations,
                    ..Default::default()
                },
            )
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == routers.len() {
            _create_router(menu).await?
        } else {
            _router_detail(field(&routers[choice], "id"), menu).await?
        }
    }
}
