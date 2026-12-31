use super::definitions::contracts::{localize, CommandUi, MenuItem};
use crate::{
    core::{models::providers::ModelConfigurationView, ports::settings::SettingsPort},
    localization::Localization,
};
use serde_json::json;
use std::{collections::BTreeSet, sync::Arc};
use unicode_casefold::UnicodeCaseFold;

pub fn _format_context_limit(limit: i64) -> String {
    if limit >= 1_000_000 {
        format!("{}M", limit / 1_000_000)
    } else if limit >= 1_000 {
        format!("{}K", limit / 1_000)
    } else {
        limit.to_string()
    }
}

pub type ModelGroup = Arc<dyn Fn(&str) -> String + Send + Sync>;
pub type ModelGroupOrder = Arc<dyn Fn(&str) -> i64 + Send + Sync>;
#[derive(Default, Clone)]
pub struct ModelMenuOptions {
    pub current_id: String,
    pub current_provider_id: String,
    pub provider_name: String,
    pub title: String,
    pub group_labels: Option<Vec<String>>,
    pub live_group_labels: Option<Arc<parking_lot::RwLock<Vec<String>>>>,
    pub model_group: Option<ModelGroup>,
    pub model_group_order: Option<ModelGroupOrder>,
    pub action_indices: Vec<usize>,
    pub catalog: bool,
}

pub fn pinned_models(settings: &dyn SettingsPort) -> BTreeSet<(String, String)> {
    settings
        .get("pinned_models", json!([]))
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|e| Some((e[0].as_str()?.into(), e[1].as_str()?.into())))
        .collect()
}

pub fn toggle_model_pin(
    settings: &dyn SettingsPort,
    id: (String, String),
) -> Result<BTreeSet<(String, String)>, String> {
    let mut pins = pinned_models(settings);
    if !pins.remove(&id) {
        pins.insert(id);
    }
    settings.set_value("pinned_models", json!(pins))?;
    Ok(pins)
}

pub struct ModelSelector {
    pub settings: Arc<dyn SettingsPort>,
    pub models: Vec<ModelConfigurationView>,
    pub options: ModelMenuOptions,
    pub groups: Vec<String>,
    pub order: Vec<usize>,
    pub query: String,
    pub selected: usize,
    pub pinned_count: usize,
    pub pinned_models: BTreeSet<(String, String)>,
    base_order: Vec<usize>,
    pub fields: Vec<[String; 4]>,
    haystacks: Vec<String>,
    pub revision: usize,
}
impl ModelSelector {
    pub fn new(
        settings: Arc<dyn SettingsPort>,
        models: Vec<ModelConfigurationView>,
        options: ModelMenuOptions,
    ) -> Result<Self, String> {
        let mut base_order = (0..models.len()).collect::<Vec<_>>();
        let groups = if let Some(labels) = &options.group_labels {
            if labels.len() != models.len() {
                return Err("group_labels must match the model count".into());
            }
            labels.clone()
        } else if models.is_empty() {
            vec![]
        } else {
            let (Some(group), Some(order)) = (&options.model_group, &options.model_group_order)
            else {
                return Err("model grouping callbacks are required without group_labels".into());
            };
            let labels = models
                .iter()
                .map(|m| {
                    group(if m.display_name.is_empty() {
                        &m.model_id
                    } else {
                        &m.display_name
                    })
                })
                .collect::<Vec<_>>();
            base_order.sort_by_key(|&i| (order(&labels[i]), models[i].display_name.clone()));
            labels
        };
        let haystacks = models
            .iter()
            .enumerate()
            .map(|(i, m)| {
                format!(
                    "{} {} {}",
                    m.display_name,
                    m.model_id,
                    if options.group_labels.is_some() {
                        &groups[i]
                    } else {
                        ""
                    }
                )
                .case_fold()
                .collect::<String>()
            })
            .collect();
        let pinned_models = if options.catalog {
            pinned_models(settings.as_ref())
        } else {
            BTreeSet::new()
        };
        let fields = models
            .iter()
            .map(|m| Self::metadata(m, options.catalog))
            .collect();
        let mut panel = Self {
            settings,
            models,
            options,
            groups,
            order: vec![],
            query: String::new(),
            selected: 0,
            pinned_count: 0,
            pinned_models,
            base_order,
            fields,
            haystacks,
            revision: 0,
        };
        panel.rebuild();
        panel.selected = panel
            .order
            .iter()
            .position(|&index| panel.active(index))
            .unwrap_or_default();
        Ok(panel)
    }
    pub fn active(&self, index: usize) -> bool {
        let model = &self.models[index];
        model.model_id == self.options.current_id
            && (!self.options.catalog || model.provider_id == self.options.current_provider_id)
    }
    fn identity(&self, index: usize) -> (String, String) {
        let model = &self.models[index];
        (model.provider_id.clone(), model.model_id.clone())
    }
    pub fn action(&self, index: usize) -> bool {
        self.options.action_indices.contains(&index)
    }
    pub fn rebuild(&mut self) {
        let search = self.query.case_fold().collect::<String>();
        let tokens: Vec<_> = search.split_whitespace().collect();
        let mut order = self
            .base_order
            .iter()
            .copied()
            .filter(|&i| {
                tokens
                    .iter()
                    .all(|&token| self.haystacks[i].contains(token))
            })
            .collect::<Vec<_>>();
        if self.options.catalog {
            let mut providers = Vec::new();
            for &i in &order {
                let id = &self.models[i].provider_id;
                if !providers.contains(&id) {
                    providers.push(id)
                }
            }
            order.sort_by_key(|&i| {
                (
                    self.action(i),
                    providers
                        .iter()
                        .position(|&p| p == &self.models[i].provider_id),
                )
            });
            let mut pinned = order
                .iter()
                .copied()
                .filter(|&i| !self.action(i) && self.pinned_models.contains(&self.identity(i)))
                .collect::<Vec<_>>();
            self.pinned_count = pinned.len();
            pinned.append(&mut order);
            order = pinned;
        }
        self.order = order;
        self.selected = self.selected.min(self.order.len().saturating_sub(1));
        self.revision += 1;
    }
    pub fn original(&self, position: usize) -> Option<usize> {
        self.order.get(position).copied()
    }
    pub fn items(&self) -> Vec<MenuItem> {
        self.order
            .iter()
            .enumerate()
            .map(|(pos, &index)| MenuItem {
                label: self.label(pos, index),
                hint: self.groups[index].clone(),
                value: self.models[index].model_id.clone(),
            })
            .collect()
    }
    pub fn label(&self, pos: usize, index: usize) -> String {
        let m = &self.models[index];
        let mut text = if m.display_name.is_empty() {
            m.model_id.clone()
        } else {
            m.display_name.clone()
        };
        if pos < self.pinned_count {
            text.push_str(&format!(" ({})", m.provider_id))
        }
        text
    }
    pub fn catalog_entry(&self, index: usize) -> Option<(&[String; 4], bool)> {
        if !self.options.catalog || self.action(index) {
            return None;
        }
        Some((
            self.fields.get(index)?,
            self.pinned_models.contains(&self.identity(index)),
        ))
    }
    pub fn toggle_pin(&mut self) -> Result<bool, String> {
        let Some(index) = self
            .original(self.selected)
            .filter(|&i| self.options.catalog && !self.action(i))
        else {
            return Ok(false);
        };
        self.pinned_models = toggle_model_pin(self.settings.as_ref(), self.identity(index))?;
        let keep = if self.pinned_models.contains(&self.identity(index)) {
            None
        } else if self.selected >= self.pinned_count {
            Some(self.selected.saturating_sub(1))
        } else {
            Some(self.selected)
        };
        self.rebuild();
        self.selected = keep
            .or_else(|| self.order.iter().position(|&i| i == index))
            .unwrap_or_default()
            .min(self.order.len().saturating_sub(1));
        Ok(true)
    }
    pub fn title(&self) -> String {
        if !self.options.title.is_empty() {
            return self.options.title.clone();
        }
        if !self.options.provider_name.is_empty() {
            let args = json!({"name":self.options.provider_name});
            if let Ok(title) =
                Localization::new(&*self.settings).t("menu.models_for", args.as_object().unwrap())
            {
                return title;
            }
        }
        localize(&*self.settings, "menu.model_title")
    }
    fn metadata(model: &ModelConfigurationView, catalog: bool) -> [String; 4] {
        let price = |value: f64| {
            if catalog {
                format!("{value:.2}$")
            } else {
                format!("${value:.2}")
            }
        };
        [
            price(model.input_price),
            price(model.output_price),
            _format_context_limit(model.context_window),
            model.model_id.clone(),
        ]
    }
    pub fn refresh_groups(&mut self) -> bool {
        let Some(labels) = self.options.live_group_labels.as_ref() else {
            return false;
        };
        let labels = labels.read();
        if labels.len() != self.groups.len() || *labels == self.groups {
            return false;
        }
        self.groups.clone_from(&labels);
        self.revision = self.revision.wrapping_add(1);
        true
    }
}

pub async fn activate_model(
    context: &super::definitions::contracts::CommandContext,
    provider_id: &str,
    model_id: &str,
) -> Result<(), String> {
    let display = context
        .providers
        .get_provider(provider_id)
        .and_then(|p| p.models.into_iter().find(|m| m.model_id == model_id))
        .map(|m| m.display_name)
        .unwrap_or_else(|| model_id.to_owned());
    context
        .runtime
        .activate_model(provider_id, model_id, &display)
        .await?;
    context.settings.set_values(serde_json::Map::from_iter([
        ("active_api".into(), provider_id.into()),
        ("active_api_model".into(), model_id.into()),
    ]))
}

pub async fn select_api_model_menu(
    models: Vec<ModelConfigurationView>,
    options: ModelMenuOptions,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<Option<usize>, String> {
    if models.is_empty() {
        return Ok(None);
    }
    Ok(ui
        .choose_models(ModelSelector::new(settings, models, options)?)
        .await)
}
