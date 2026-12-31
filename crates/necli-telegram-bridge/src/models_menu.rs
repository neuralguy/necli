use super::{
    commands::{MenuResult, TelegramMenu, TelegramServices},
    constants::{BUTTON_LABEL_LIMIT, MODEL_PAGE_SIZE},
    keyboards::Rows,
    menu_helpers::{clamp_page, filter_entries},
    view_helpers::{clip, escape_html},
};
use crate::core::models::providers::ModelConfigurationView;
use serde_json::{json, Value};
pub fn collect_models(services: &TelegramServices) -> Vec<(String, ModelConfigurationView)> {
    let active = services.settings.get("active_api", Value::Null);
    let mut providers = services.providers.list_providers();
    providers.retain(|p| p.enabled);
    providers.sort_by_key(|p| active != p.descriptor.id);
    providers
        .into_iter()
        .flat_map(|p| {
            p.models
                .into_iter()
                .map(move |m| (p.descriptor.id.clone(), m))
        })
        .collect()
}
impl TelegramMenu {
    pub fn _is_active_model(&self, id: &str, model: &str) -> bool {
        self.get("active_api") == id && self.get("active_api_model") == model
    }
    pub fn _models_view(&self, page: i64) -> (usize, usize) {
        let models = collect_models(&self.services);
        let mut d = self.state.data.lock();
        let mut entries = filter_entries(models, &d.model_filter, |(id, m)| {
            format!("{id} {} {}", m.model_id, m.display_name)
        });
        d.model_purpose = if d.route_pick_for.is_none() {
            let pins = self.get("pinned_models");
            entries.sort_by_key(|(id, m)| {
                !pins
                    .as_array()
                    .is_some_and(|pins| pins.contains(&json!([id, m.model_id])))
            });
            "m"
        } else {
            "r"
        }
        .into();
        d.model_entries = entries;
        d.model_generation = format!("{:016x}", rand::random::<u64>());
        let pages = d.model_entries.len().div_ceil(MODEL_PAGE_SIZE).max(1);
        (clamp_page(page, pages), pages)
    }
    pub fn _models_text(&self, page: usize, pages: usize) -> String {
        let d = self.state.data.lock();
        let mut lines = vec![
            format!("🤖 <b>{}</b>", self.t("tgm.models_title")),
            format!(
                "<i>{} · {}</i>",
                self.tr("tgm.page", json!({"i":page+1,"n":pages})),
                d.model_entries.len()
            ),
        ];
        if !d.model_filter.is_empty() {
            lines.push(format!(
                "<i>{}</i>",
                self.tr(
                    "tgm.filter_active",
                    json!({"query":escape_html(&d.model_filter)})
                )
            ))
        }
        let guide = if d.route_pick_for.is_some() {
            "tgm.route_model_guide"
        } else {
            "tgm.models_guide"
        };
        lines.push(String::new());
        lines.push(escape_html(self.t(guide)));
        lines.join("\n")
    }
    pub fn models_keyboard(&self, page: usize, pages: usize) -> Rows {
        let d = self.state.data.lock();
        let mut rows = vec![];
        let mut back = "mdlback";
        if d.route_pick_for.is_none() {
            let mut label = self.t("tgm.filter_btn");
            if !d.model_filter.is_empty() {
                label.push_str(&format!(": {}", clip(&d.model_filter, 12)))
            }
            back = "menu:settings";
            rows.push(vec![
                (label, "mdlfilter".into()),
                (self.t("tgm.routers_btn"), "menu:routers".into()),
            ])
        }
        let buttons = d
            .model_entries
            .iter()
            .enumerate()
            .skip(page * MODEL_PAGE_SIZE)
            .take(MODEL_PAGE_SIZE)
            .map(|(index, (id, m))| {
                let mark = if self._is_active_model(id, &m.model_id) {
                    "✅"
                } else {
                    "🤖"
                };
                (
                    format!(
                        "{mark} {}",
                        clip(&format!("{id}:{}", m.display_name), BUTTON_LABEL_LIMIT - 2)
                    ),
                    format!("mdlsel:{}:{}:{index}", d.model_purpose, d.model_generation),
                )
            })
            .collect::<Vec<_>>();
        rows.extend(buttons.chunks(2).map(|r| r.to_vec()));
        let arrows = self.arrows("mdl", page, pages);
        if !arrows.is_empty() {
            rows.push(arrows)
        }
        rows.push(self.back(back));
        rows
    }
    pub async fn show_models(&self, cb: Option<&Value>, page: i64) -> MenuResult {
        let (page, pages) = self._models_view(page);
        self.bridge
            .show_button_card(
                cb,
                &self._models_text(page, pages),
                &self.models_keyboard(page, pages),
            )
            .await
    }
    pub async fn select_model(&self, cb: &Value, index: usize) -> MenuResult {
        let selected = self.state.data.lock().model_entries.get(index).cloned();
        let Some((id, m)) = selected else {
            self.bridge
                .answer_callback(cb, &self.t("tgm.no_models"), true)
                .await;
            return Ok(());
        };
        if self
            .request_model_switch(cb, &id, &m.model_id, &m.display_name)
            .await
        {
            self.show_models(Some(cb), 0).await?
        }
        Ok(())
    }
    pub async fn flow_model_filter(&self, cb: &Value) -> MenuResult {
        let hint = format!(
            "<b>{}</b>\n{}",
            self.t("tgm.filter_btn"),
            self.t("tgm.filter_hint")
        );
        let Some(query) = self.ask(&hint, Default::default()).await? else {
            return self.show_models(Some(cb), 0).await;
        };
        let query = query.trim();
        self.state.data.lock().model_filter =
            if matches!(query.to_lowercase().as_str(), "-" | "off") {
                String::new()
            } else {
                query.into()
            };
        self.show_models(None, 0).await
    }
}
