use crate::core::ports::settings::SettingsPort;
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    Exa,
    Tavily,
    Parser,
}

pub const SOURCES: [Source; 3] = [Source::Exa, Source::Tavily, Source::Parser];

pub struct WebSearchConfig {
    pub order: [Source; 3],
    pub exa_key: String,
    pub tavily_key: String,
}

impl Default for WebSearchConfig {
    fn default() -> Self {
        Self {
            order: SOURCES,
            exa_key: String::new(),
            tavily_key: String::new(),
        }
    }
}

impl WebSearchConfig {
    pub fn load(settings: &dyn SettingsPort) -> Self {
        let key = |name| {
            settings
                .get(name, Value::Null)
                .as_str()
                .unwrap_or_default()
                .trim()
                .to_owned()
        };
        let order =
            serde_json::from_value::<[Source; 3]>(settings.get("web_search_order", Value::Null))
                .ok()
                .filter(|order| SOURCES.iter().all(|s| order.contains(s)))
                .unwrap_or(SOURCES);
        Self {
            order,
            exa_key: key("web_exa_key"),
            tavily_key: key("web_tavily_key"),
        }
    }
}
