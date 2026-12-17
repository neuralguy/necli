use super::{
    commands::{MenuResult, TelegramMenu},
    constants::{BUTTON_LABEL_LIMIT, MODEL_PAGE_SIZE},
    menu_helpers::{clamp_page, filter_entries},
    menu_state::RouteTarget,
    providers::{activate_model_runtime, provider_command},
    view_helpers::{clip, escape_html},
};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};

fn field<'a>(item: &'a JsonMap, key: &str) -> &'a str {
    item.get(key).and_then(Value::as_str).unwrap_or_default()
}
fn routes(item: &JsonMap) -> &[Value] {
    item.get("routes")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or_default()
}
fn enabled(item: &JsonMap) -> bool {
    item.get("enabled").and_then(Value::as_bool).unwrap_or(true)
}
fn _routers_haystack(item: &JsonMap) -> String {
    format!("{} {}", field(item, "name"), field(item, "id"))
}
fn _router_label(item: &JsonMap) -> String {
    let mark = if enabled(item) { "🟢" } else { "🔴" };
    format!(
        "{mark} {}",
        clip(
            &format!("{} ({})", field(item, "name"), routes(item).len()),
            BUTTON_LABEL_LIMIT - 2
        )
    )
}

impl TelegramMenu {
    pub fn router(&self, id: &str) -> Option<JsonMap> {
        self.services
            .providers
            .routers()
            .into_iter()
            .find(|r| field(r, "id") == id)
    }
    fn _refresh_router_runtime(&self) -> MenuResult {
        self.services
            .providers
            .execute(provider_command("", "reload", json!({})))?;
        self.services.runtime.invalidate_model();
        Ok(())
    }
    fn route_name(&self, provider: &str, model: &str) -> String {
        self.services
            .providers
            .get_provider(provider)
            .and_then(|p| p.models.into_iter().find(|m| m.model_id == model))
            .map_or_else(|| model.to_owned(), |m| m.display_name)
    }
    fn _route_title(&self, route: &Value) -> String {
        let id = route["provider_id"].as_str().unwrap_or_default();
        let model = route["model_id"].as_str().unwrap_or_default();
        format!("{id}:{}", self.route_name(id, model))
    }

    pub async fn show_routers(&self, cb: Option<&Value>, page: i64) -> MenuResult {
        let filter = self.state.data.lock().router_filter.clone();
        let routers = filter_entries(
            self.services.providers.routers(),
            &filter,
            _routers_haystack,
        );
        let pages = routers.len().div_ceil(MODEL_PAGE_SIZE).max(1);
        let page = clamp_page(page, pages);
        let mut label = self.t("tgm.filter_btn");
        if !filter.is_empty() {
            label.push_str(&format!(": {}", clip(&filter, 12)));
        }
        let mut rows = vec![vec![
            (label, "rtrfilter".into()),
            (self.t("tgm.add_btn"), "rtradd".into()),
        ]];
        let buttons = routers
            .iter()
            .skip(page * MODEL_PAGE_SIZE)
            .take(MODEL_PAGE_SIZE)
            .map(|r| (_router_label(r), format!("rtrsel:{}", field(r, "id"))))
            .collect::<Vec<_>>();
        rows.extend(buttons.chunks(2).map(|p| p.to_vec()));
        let arrows = self.arrows("rtr", page, pages);
        if !arrows.is_empty() {
            rows.push(arrows);
        }
        let mut text = format!(
            "🔀 <b>{}</b>\n<i>{} · {}</i>",
            self.t("tgm.routers_title"),
            self.tr("tgm.page", json!({"i":page+1,"n":pages})),
            routers.len()
        );
        if !filter.is_empty() {
            text.push_str(&format!(
                "\n<i>{}</i>",
                self.tr("tgm.filter_active", json!({"query":escape_html(&filter)}))
            ));
        }
        text.push_str(&format!("\n\n{}", escape_html(self.t("tgm.routers_guide"))));
        self.show(cb, &text, &rows).await
    }
    pub async fn show_router_detail(&self, cb: Option<&Value>, id: &str) -> MenuResult {
        let Some(r) = self.router(id) else {
            return self.show_routers(cb, 0).await;
        };
        let balance = self
            .services
            .providers
            .execute(provider_command(id, "router_balance", json!({})))?
            .as_f64()
            .unwrap_or_default();
        let balance_text = if balance != 0.0 {
            format!(" · {balance:.2}$")
        } else {
            String::new()
        };
        let marker = if enabled(&r) { "●" } else { "○" };
        let mut lines = vec![
            format!("🔀 <b>{}</b> {marker}", escape_html(field(&r, "name"))),
            format!("<code>{}</code>{balance_text}", escape_html(id)),
        ];
        for route in routes(&r) {
            lines.push(format!("  • {}", escape_html(self._route_title(route))));
        }
        let route_label = self.tr("tgm.routes_title", json!({"name":""}));
        let toggle = if enabled(&r) {
            "tgm.toggle_disable"
        } else {
            "tgm.toggle_enable"
        };
        let mode = field(&r, "mode");
        let timeout = r
            .get("timeout_seconds")
            .and_then(Value::as_f64)
            .map_or_else(|| self.t("routers.timeout_off"), |n| format!("{n} s"));
        let mut rows = vec![
            vec![
                (self.t(toggle), format!("rttgl:{id}")),
                (self.t("tgm.rename_btn"), format!("rtren:{id}")),
            ],
            vec![(
                clip(
                    &format!("🔀 {}", route_label.trim_end_matches([' ', '·'])),
                    BUTTON_LABEL_LIMIT,
                ),
                format!("rtroutes:{id}"),
            )],
            vec![(
                format!("⏱️ {}: {timeout}", self.t("routers.timeout")),
                format!("rtrtime:{id}"),
            )],
            vec![(
                format!("🧩 {}", self.t(&format!("routers.{mode}"))),
                format!("rtrmode:{id}"),
            )],
            vec![(self.t("tgm.delete_btn"), format!("rtrdel:{id}"))],
        ];
        if mode == "sequential" {
            rows.push(vec![(
                format!("{}: {}", self.t("routers.rounds"), r["rounds"]),
                format!("rtrrounds:{id}"),
            )]);
            rows.push(vec![(
                format!(
                    "{}: {} s",
                    self.t("routers.round_delay_seconds"),
                    r["round_delay_seconds"].as_f64().unwrap_or_default()
                ),
                format!("rtrdelay:{id}"),
            )]);
        }
        if mode == "automatic" {
            lines.push(escape_html(self.t("routers.strength_order")));
            let decision = r
                .get("decision_route")
                .filter(|v| !v.is_null())
                .map_or_else(|| self.t("routers.use_helper"), |v| self._route_title(v));
            lines.push(format!(
                "{}: {}",
                self.t("routers.decision_model"),
                escape_html(decision)
            ));
            lines.push(escape_html(field(&r, "routing_hint")));
            rows.push(vec![(
                format!("🧠 {}", self.t("routers.decision_model")),
                format!("rtrdecision:{id}"),
            )]);
            rows.push(vec![(
                format!("📝 {}", self.t("routers.routing_hint")),
                format!("rtrhint:{id}"),
            )]);
        }
        rows.push(self.back("menu:routers"));
        self.show(cb, &lines.join("\n"), &rows).await
    }
    pub async fn show_routes(&self, cb: &Value, id: &str) -> MenuResult {
        let Some(r) = self.router(id) else {
            return self.show_routers(Some(cb), 0).await;
        };
        let mut lines = vec![format!(
            "🔀 <b>{}</b>",
            self.tr(
                "tgm.routes_title",
                json!({"name":escape_html(field(&r,"name"))})
            )
        )];
        let mut rows = vec![];
        let routes = routes(&r);
        for (i, route) in routes.iter().enumerate() {
            let title = self._route_title(route);
            lines.push(format!("  {}. {}", i + 1, escape_html(&title)));
            if routes.len() > 1 {
                rows.push(vec![(
                    format!("🗑️ {}", clip(&title, BUTTON_LABEL_LIMIT - 3)),
                    format!("rtrm:{id}:{i}"),
                )]);
            }
            if i > 0 {
                rows.push(vec![(
                    format!("⬆️ {}", self.t("routers.move_up")),
                    format!("rtrmove:{id}:{i}:-1"),
                )]);
            }
            if i + 1 < routes.len() {
                rows.push(vec![(
                    format!("⬇️ {}", self.t("routers.move_down")),
                    format!("rtrmove:{id}:{i}:1"),
                )]);
            }
        }
        rows.push(vec![(self.t("tgm.add_btn"), format!("rtadd:{id}"))]);
        rows.push(self.back(&format!("rtrsel:{id}")));
        self.show(Some(cb), &lines.join("\n"), &rows).await
    }
    fn change_router(&self, id: &str, action: &str, values: Value) -> MenuResult {
        self.services
            .providers
            .execute(provider_command(id, action, values))?;
        self._refresh_router_runtime()
    }
    pub async fn toggle_router(&self, cb: &Value, id: &str) -> MenuResult {
        if let Some(r) = self.router(id) {
            self.change_router(id, "router_enabled", json!({"enabled":!enabled(&r)}))?;
        }
        self.show_router_detail(Some(cb), id).await
    }
    pub async fn rename_router_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let raw = self
            .ask(
                &format!(
                    "<b>{}</b>\n{}",
                    self.t("tgm.rename_btn"),
                    self.t("tgm.rename_hint")
                ),
                Default::default(),
            )
            .await?;
        if let (Some(value), Some(r)) = (
            raw.as_deref()
                .map(str::trim)
                .filter(|v| !matches!(*v, "" | "-")),
            self.router(id),
        ) {
            self.change_router(id, "router_save", json!({"name":value,"routes":routes(&r)}))?;
        }
        self.show_router_detail(raw.is_none().then_some(cb), id)
            .await
    }
    pub async fn delete_router(&self, cb: &Value, id: &str) -> MenuResult {
        let active = self.services.runtime.agent_run().model();
        if active.model_id == id
            && self
                .services
                .providers
                .capabilities(&active.provider_id)
                .is_some_and(|c| c.composite)
        {
            if let Some(route) = self.router(id).and_then(|r| routes(&r).first().cloned()) {
                if self.services.runtime.turn_active() {
                    self.bridge.say(&self.t("tgm.active_router_in_use")).await;
                    return Ok(());
                }
                let provider = route["provider_id"].as_str().unwrap_or_default();
                let model = route["model_id"].as_str().unwrap_or_default();
                activate_model_runtime(
                    provider,
                    model,
                    &self.route_name(provider, model),
                    &self.services,
                )
                .await?;
            }
        }
        self.change_router(id, "router_remove", json!({}))?;
        self.bridge
            .answer_callback(cb, &self.t("tgm.router_deleted"), false)
            .await;
        self.show_routers(Some(cb), 0).await
    }
    pub async fn router_timeout_flow(&self, cb: &Value, id: &str) -> MenuResult {
        self.router_numeric_flow(cb, id, "timeout").await
    }
    pub async fn router_round_settings_flow(
        &self,
        cb: &Value,
        id: &str,
        setting: &str,
    ) -> MenuResult {
        self.router_numeric_flow(cb, id, setting).await
    }
    async fn router_numeric_flow(&self, cb: &Value, id: &str, setting: &str) -> MenuResult {
        let mut cb = Some(cb);
        let mut hint = self.t(&format!("routers.{setting}_hint"));
        loop {
            if setting != "timeout"
                && self
                    .router(id)
                    .is_none_or(|r| field(&r, "mode") != "sequential")
            {
                break;
            }
            let Some(raw) = self.ask(&hint, Default::default()).await? else {
                break;
            };
            if setting == "timeout" && self.router(id).is_none() {
                break;
            }
            cb = None;
            let raw = raw.trim();
            let values = match setting {
                "timeout" if raw.is_empty() => Some(json!({"timeout_seconds":null})),
                "timeout" => raw
                    .parse::<f64>()
                    .ok()
                    .filter(|v| v.is_finite())
                    .map(|n| json!({"timeout_seconds":(n!=0.0).then_some(n)})),
                "rounds" => raw.parse::<i64>().ok().map(|n| json!({"rounds":n})),
                _ => raw
                    .parse::<f64>()
                    .ok()
                    .filter(|v| v.is_finite())
                    .map(|n| json!({(setting):n})),
            };
            if values.is_none_or(|v| {
                self.services
                    .providers
                    .execute(provider_command(id, "router_settings", v))
                    .is_err()
            }) {
                hint = self.t(&format!("routers.{setting}_invalid"));
                continue;
            }
            self._refresh_router_runtime()?;
            break;
        }
        self.show_router_detail(cb, id).await
    }
    pub async fn select_router_mode(&self, cb: &Value, id: &str) -> MenuResult {
        let modes = ["sequential", "parallel", "automatic"];
        let mut hint = modes
            .iter()
            .enumerate()
            .map(|(i, m)| format!("{}. {}", i + 1, self.t(&format!("routers.{m}"))))
            .collect::<Vec<_>>()
            .join("\n");
        let mut cb = Some(cb);
        while let Some(raw) = self.ask(&hint, Default::default()).await? {
            cb = None;
            let text = raw.trim();
            if !matches!(text, "1" | "2" | "3") {
                hint = format!("{}\n{hint}", self.t("routers.invalid_choice"));
                continue;
            }
            self.change_router(
                id,
                "router_settings",
                json!({"mode":modes[text.parse::<usize>().unwrap()-1]}),
            )?;
            break;
        }
        self.show_router_detail(cb, id).await
    }
    pub async fn router_guidance_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let raw = self
            .ask(&self.t("routers.routing_hint_prompt"), Default::default())
            .await?;
        if let Some(hint) = raw.as_deref().map(str::trim) {
            self.change_router(
                id,
                "router_settings",
                json!({"routing_hint":if hint=="-" {""}else{hint}}),
            )?;
        }
        self.show_router_detail(raw.is_none().then_some(cb), id)
            .await
    }
    pub async fn router_decision_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let mut available = vec![];
        for p in self.services.providers.list_providers() {
            if p.enabled && !p.descriptor.capabilities.composite {
                for m in p.models {
                    available.push(json!({"provider_id":p.descriptor.id,"model_id":m.model_id}));
                }
            }
        }
        let mut labels = vec![
            self.t("routers.decision_pick_prompt"),
            format!("0. {}", self.t("routers.use_helper")),
        ];
        labels.extend(
            available
                .iter()
                .enumerate()
                .map(|(i, r)| format!("{}. {}", i + 1, escape_html(self._route_title(r)))),
        );
        let mut hint = labels.join("\n");
        let mut cb = Some(cb);
        while let Some(raw) = self.ask(&hint, Default::default()).await? {
            cb = None;
            let text = raw.trim();
            let Some(index) = text
                .parse::<usize>()
                .ok()
                .filter(|i| *i <= available.len() && text.bytes().all(|c| c.is_ascii_digit()))
            else {
                hint = format!("{}\n{hint}", self.t("routers.invalid_choice"));
                continue;
            };
            let route = index.checked_sub(1).map(|i| &available[i]);
            self.change_router(id, "router_settings", json!({"decision_route":route}))?;
            break;
        }
        self.show_router_detail(cb, id).await
    }
    pub async fn move_route(&self, cb: &Value, id: &str, index: usize, offset: i64) -> MenuResult {
        self.change_router(id, "router_move", json!({"index":index,"offset":offset}))?;
        self.show_routes(cb, id).await
    }
    pub async fn remove_route(&self, cb: &Value, id: &str, index: usize) -> MenuResult {
        if let Some(r) = self.router(id) {
            let mut routes = routes(&r).to_vec();
            if routes.len() > 1 && index < routes.len() {
                routes.remove(index);
                self.change_router(
                    id,
                    "router_save",
                    json!({"name":field(&r,"name"),"routes":routes}),
                )?;
            }
        }
        self.show_routes(cb, id).await
    }
    pub async fn add_route_pick(&self, cb: Option<&Value>, target: RouteTarget) -> MenuResult {
        self.state.data.lock().route_pick_for = Some(target);
        self.show_models(cb, 0).await
    }
    pub async fn append_selected_route(&self, cb: &Value, index: usize) -> MenuResult {
        let (target, entry) = {
            let mut d = self.state.data.lock();
            (d.route_pick_for.take(), d.model_entries.get(index).cloned())
        };
        let (Some(target), Some((provider, model))) = (target, entry) else {
            return self.show_routers(Some(cb), 0).await;
        };
        let route = json!({"provider_id":provider,"model_id":model.model_id});
        let (id, values) = match target {
            RouteTarget::Model(kind, name) if kind == "new" => {
                let routers = self.services.providers.routers();
                let mut sequence = 1;
                while routers
                    .iter()
                    .any(|r| field(r, "id") == format!("router-{sequence}"))
                {
                    sequence += 1;
                }
                (
                    format!("router-{sequence}"),
                    json!({"name":name,"routes":[route]}),
                )
            }
            RouteTarget::Router(id) => {
                let Some(r) = self.router(&id) else {
                    return self.show_routers(Some(cb), 0).await;
                };
                let mut routes = routes(&r).to_vec();
                routes.push(route);
                (id, json!({"name":field(&r,"name"),"routes":routes}))
            }
            _ => return self.show_routers(Some(cb), 0).await,
        };
        self.change_router(&id, "router_save", values)?;
        self.show_routes(cb, &id).await
    }
    pub async fn create_router_flow(&self, cb: &Value) -> MenuResult {
        let raw = self
            .ask(
                &format!(
                    "➕ <b>{}</b>\n{}",
                    self.t("tgm.routers_title"),
                    self.t("tgm.router_name_hint")
                ),
                Default::default(),
            )
            .await?;
        let Some(name) = raw.as_deref().map(str::trim).filter(|n| !n.is_empty()) else {
            return self.show_routers(Some(cb), 0).await;
        };
        self.add_route_pick(None, RouteTarget::Model("new".into(), name.into()))
            .await
    }
    pub async fn flow_router_filter(&self, cb: &Value) -> MenuResult {
        let raw = self
            .ask(
                &format!(
                    "<b>{}</b>\n{}",
                    self.t("tgm.filter_btn"),
                    self.t("tgm.filter_hint")
                ),
                Default::default(),
            )
            .await?;
        if let Some(query) = raw.as_deref().map(str::trim) {
            self.state.data.lock().router_filter =
                if query == "-" || query.eq_ignore_ascii_case("off") {
                    String::new()
                } else {
                    query.into()
                };
        }
        self.show_routers(raw.is_none().then_some(cb), 0).await
    }
}
