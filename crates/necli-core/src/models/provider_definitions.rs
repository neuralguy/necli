use super::constants::DEFAULT_CONTEXT_LIMIT;
use super::primitives::JsonMap;
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};

/// Описание одной модели у провайдера.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ApiModelInfo {
    pub id: String,
    pub display_name: String,
    pub context_window: i64,
    pub input_price: f64,
    pub output_price: f64,
}

impl Default for ApiModelInfo {
    fn default() -> Self {
        Self {
            id: Default::default(),
            display_name: Default::default(),
            context_window: DEFAULT_CONTEXT_LIMIT,
            input_price: Default::default(),
            output_price: Default::default(),
        }
    }
}

/// Полное описание API-провайдера из JSON.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ApiProviderDefinition {
    pub id: String,
    pub name: String,
    pub r#type: String,
    pub base_url: String,
    pub api_format: String,
    pub models: Vec<ApiModelInfo>,
    pub default_model: String,
    pub default_headers: IndexMap<String, String>,
    pub requires_auth: bool,
    pub auth_header: String,
    pub auth_prefix: String,
    pub timeout: i64,
    pub proxy: String,
    pub extra: JsonMap,
    pub enabled: bool,
    pub streaming: bool,
}

impl Default for ApiProviderDefinition {
    fn default() -> Self {
        Self {
            id: Default::default(),
            name: Default::default(),
            r#type: Default::default(),
            base_url: Default::default(),
            api_format: "openai".into(),
            models: Default::default(),
            default_model: Default::default(),
            default_headers: Default::default(),
            requires_auth: true,
            auth_header: "Authorization".into(),
            auth_prefix: "Bearer".into(),
            timeout: 120,
            proxy: Default::default(),
            extra: Default::default(),
            enabled: true,
            streaming: true,
        }
    }
}

pub const SUPPORTED_API_FORMATS: &[&str] = &["openai", "anthropic"];
pub static API_FORMAT_WIRING: std::sync::LazyLock<
    IndexMap<&'static str, IndexMap<&'static str, &'static str>>,
> = std::sync::LazyLock::new(|| {
    IndexMap::from([
        (
            "openai",
            IndexMap::from([("type", "openai_compatible"), ("base_url", "")]),
        ),
        (
            "anthropic",
            IndexMap::from([
                ("type", "anthropic"),
                ("base_url", "https://api.anthropic.com"),
            ]),
        ),
    ])
});

impl ApiProviderDefinition {
    pub fn get_model_info(&self, model_id: &str) -> Option<&ApiModelInfo> {
        self.models
            .iter()
            .find(|m| m.id == model_id)
            .or_else(|| self.models.iter().find(|m| m.display_name == model_id))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn keeps_defaults_and_prefers_exact_ids_over_display_names() {
        let p = ApiProviderDefinition {
            models: vec![
                ApiModelInfo {
                    id: "a".into(),
                    display_name: "b".into(),
                    ..Default::default()
                },
                ApiModelInfo {
                    id: "b".into(),
                    display_name: "c".into(),
                    ..Default::default()
                },
            ],
            ..Default::default()
        };
        assert_eq!(p.get_model_info("b").unwrap().id, "b");
        assert_eq!(p.get_model_info("c").unwrap().id, "b");
        assert!(p.get_model_info("B").is_none());
        assert!(p.requires_auth && p.enabled && p.streaming);
        assert_eq!(p.models[0].context_window, 1_000_000);
        assert_eq!(
            API_FORMAT_WIRING["anthropic"]["base_url"],
            "https://api.anthropic.com"
        );
        assert_eq!(serde_json::to_value(p).unwrap()["type"], "");
    }
}
