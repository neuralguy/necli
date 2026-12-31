use super::super::definitions::contracts::{localize, CommandUi, MenuItem};
use crate::core::ports::settings::SettingsPort;
use serde_json::{Map, Value};
use std::collections::BTreeMap;

pub fn set_theme(name: &str, variant: &str, settings: &dyn SettingsPort) -> Result<(), String> {
    let extend = if name.starts_with("themes/") {
        format!("{name}.toml")
    } else {
        format!("builtin:themes/{name}.toml")
    };
    settings.set_values(Map::from_iter([
        ("extend".into(), extend.into()),
        ("variant".into(), variant.into()),
    ]))
}

pub fn get_active_theme_name(settings: &dyn SettingsPort) -> Result<String, String> {
    let v = settings.get("extend", Value::Null);
    let s = v.as_str().ok_or("missing theme reference")?;
    let s = s.strip_prefix("builtin:themes/").unwrap_or(s);
    Ok(s.strip_suffix(".toml").unwrap_or(s).into())
}

pub fn get_active_variant(settings: &dyn SettingsPort) -> Value {
    settings.get("variant", "dark".into())
}

pub struct ThemeRow {
    pub name: String,
    pub variants: Vec<String>,
    pub current: usize,
    document: Map<String, Value>,
}
impl ThemeRow {
    pub fn variant(&self) -> &str {
        &self.variants[self.current]
    }
    pub fn document(&self) -> Option<&Map<String, Value>> {
        self.document.get(self.variant())?.as_object()
    }
}

pub struct ThemeSelector {
    pub rows: Vec<ThemeRow>,
    pub order: Vec<usize>,
    pub selected: usize,
    active: (String, String),
    pub title: String,
    pub hint: String,
    pub no_data: String,
    pub search: String,
    pub icons: BTreeMap<String, String>,
}
impl ThemeSelector {
    pub fn new(settings: &dyn SettingsPort) -> Result<Self, String> {
        let active = (
            get_active_theme_name(settings).unwrap_or_default(),
            get_active_variant(settings)
                .as_str()
                .unwrap_or("dark")
                .to_owned(),
        );
        let catalog = settings.get("ui.themes", Value::Null);
        let mut rows = vec![];
        let mut icons = BTreeMap::new();
        for (label, value) in catalog.as_object().ok_or("Missing theme catalog")? {
            let variants = value["variants"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect::<Vec<_>>();
            if variants.is_empty() {
                continue;
            }
            for v in &variants {
                icons.entry(v.clone()).or_insert_with(|| {
                    settings
                        .get(&format!("menu_icons.theme_{v}"), "".into())
                        .as_str()
                        .unwrap_or("")
                        .to_owned()
                });
            }
            let current = if label == &active.0 {
                variants.iter().position(|v| v == &active.1).unwrap_or(0)
            } else {
                0
            };
            rows.push(ThemeRow {
                name: label.clone(),
                variants,
                current,
                document: value.as_object().unwrap().clone(),
            });
        }
        let selected = rows
            .iter()
            .position(|row| row.name == active.0)
            .unwrap_or(0);
        let order = (0..rows.len()).collect();
        Ok(Self {
            rows,
            order,
            selected,
            active,
            title: localize(settings, "themes.title"),
            hint: localize(settings, "themes.hint_variants"),
            no_data: localize(settings, "common.no_data"),
            search: localize(settings, "menu.card_search"),
            icons,
        })
    }
    pub fn items(&self) -> Vec<MenuItem> {
        self.order
            .iter()
            .map(|&i| MenuItem::label(self.rows[i].name.clone()))
            .collect()
    }
    pub fn choices(&self) -> Vec<(String, String)> {
        self.rows
            .iter()
            .flat_map(|row| {
                row.variants
                    .iter()
                    .map(|variant| (row.name.clone(), variant.clone()))
            })
            .collect()
    }
    pub fn choice_at(&self, index: usize) -> Option<(String, String)> {
        let row = &self.rows[*self.order.get(index)?];
        Some((row.name.clone(), row.variant().into()))
    }
    pub fn active_at(&self, index: usize) -> bool {
        self.choice_at(index).is_some_and(|v| v == self.active)
    }
}

pub async fn themes_interactive(
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let selector = ThemeSelector::new(settings)?;
    let current = selector.active.clone();
    let Some((name, variant)) = ui.choose_theme(selector).await else {
        return Ok(());
    };
    set_theme(&name, &variant, settings)?;
    if (name, variant) != current {
        ui.on_theme_change().await?;
    }
    Ok(())
}
