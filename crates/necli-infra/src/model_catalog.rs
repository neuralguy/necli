use crate::core::{model_mapper::value_text, models::constants::DEFAULT_CONTEXT_LIMIT};
use serde_json::Value;
use std::collections::{BTreeSet, HashSet};
use unicode_casefold::UnicodeCaseFold;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ModelPricing {
    pub input_price: f64,
    pub output_price: f64,
}
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ModelDefinition {
    pub display_name: &'static str,
    pub identifiers: &'static [&'static str],
    pub pricing: ModelPricing,
}

macro_rules! define {
    ($display:literal, [$($name:literal),+], $input:literal, $output:literal) => {
        ModelDefinition {display_name:$display, identifiers:&[$($name),+], pricing:ModelPricing{input_price:$input,output_price:$output}}
    };
}
pub const MODEL_DEFINITIONS: &[ModelDefinition] = &[
    define!("GPT-6.3 Astra", ["gpt-6.3-astra"], 8.0, 40.0),
    define!("GPT-6.2 Sol", ["gpt-6.2-sol"], 2.0, 10.0),
    define!("GPT-6 Astra", ["gpt-6-astra"], 10.0, 50.0),
    define!("GPT-6.1 Sol", ["gpt-6.1-sol"], 2.0, 10.0),
    define!("GPT-6.1 Terra", ["gpt-6.1-terra"], 1.0, 5.0),
    define!("GPT-6 Luna", ["gpt-6-luna"], 0.1, 0.5),
    define!("GPT-5.6 Sol", ["gpt-5.6-sol", "gpt-5.6"], 4.0, 20.0),
    define!("GPT-5.6 Terra", ["gpt-5.6-terra"], 2.0, 12.0),
    define!("GPT-5.6 Luna", ["gpt-5.6-luna"], 0.2, 1.2),
    define!("Claude Fable 5", ["claude-fable-5"], 10.0, 50.0),
    define!("Claude Opus 5", ["claude-opus-5"], 5.0, 25.0),
    define!("Claude Sonnet 5", ["claude-sonnet-5"], 2.0, 10.0),
    define!(
        "Claude Haiku 4.5",
        ["claude-haiku-4-5-20251001", "claude-haiku-4-5"],
        1.0,
        5.0
    ),
    define!("Gemini 3.7 Flash", ["gemini-3.7-flash"], 0.75, 3.75),
    define!("Gemini 3.6 Flash", ["gemini-3.6-flash"], 0.75, 3.75),
    define!("Gemini 3.5 Flash", ["gemini-3.5-flash"], 1.5, 9.0),
    define!("Gemini 3.5 Flash-Lite", ["gemini-3.5-flash-lite"], 0.3, 2.5),
    define!("Gemini 3.1 Pro", ["gemini-3.1-pro-preview"], 2.0, 12.0),
    define!(
        "Gemini 3.1 Flash-Lite",
        ["gemini-3.1-flash-lite"],
        0.25,
        1.5
    ),
    define!("Gemini 3 Flash", ["gemini-3-flash-preview"], 0.5, 3.0),
    define!("Gemini 2.5 Pro", ["gemini-2.5-pro"], 1.25, 10.0),
    define!("Gemini 2.5 Flash", ["gemini-2.5-flash"], 0.3, 2.5),
    define!("Gemini 2.5 Flash-Lite", ["gemini-2.5-flash-lite"], 0.1, 0.4),
    define!("Grok 4.6", ["grok-4.6", "grok-4.6-latest"], 2.0, 6.0),
    define!("DeepSeek V4 Pro", ["deepseek-v4-pro"], 1.32, 3.96),
    define!("DeepSeek V4 Flash", ["deepseek-v4-flash"], 0.44, 1.32),
    define!("Kimi K3", ["kimi-k3"], 3.0, 15.0),
    define!("Qwen 3.8 Max", ["qwen3.8-max"], 2.0, 6.0),
    define!("Qwen 3.8 Flash", ["qwen3.8-flash"], 0.15, 0.47),
    define!("GLM 5.3", ["glm-5.3"], 1.4, 4.4),
    define!("GLM 5.3 Flash", ["glm-5.3-flash"], 0.15, 0.5),
    define!(
        "GPT OSS 120B",
        ["openai/gpt-oss-120b", "gpt-oss-120b"],
        0.15,
        0.6
    ),
    define!(
        "GPT OSS 20B",
        ["openai/gpt-oss-20b", "gpt-oss-20b"],
        0.075,
        0.3
    ),
];

pub const MODEL_GROUPS: &[(&str, &[&str])] = &[
    ("claude", &["claude", "fable", "opus", "sonnet", "haiku"]),
    ("grok", &["grok"]),
    ("gpt", &["gpt", "openai"]),
    ("qwen", &["qwen"]),
    ("kimi", &["kimi", "moonshot"]),
    ("gemini", &["gemini"]),
    ("deepseek", &["deepseek"]),
    ("glm", &["glm"]),
];

fn fold(s: &str) -> String {
    s.case_fold().collect()
}
fn field(model: &Value, key: &str) -> String {
    model.get(key).map(value_text).unwrap_or_default()
}
pub fn _configured_models(providers: &[Value]) -> impl Iterator<Item = &Value> {
    providers
        .iter()
        .flat_map(|p| p["models"].as_array().into_iter().flatten())
}
pub fn _normalize_search_value(value: &str) -> String {
    value
        .case_fold()
        .filter(|c| !" -_./".contains(*c))
        .collect()
}
pub fn _numeric_config_value(config: &Value, key: &str, default: Value) -> Result<Value, String> {
    match &config[key] {
        Value::Null => Ok(default),
        v @ (Value::String(_) | Value::Bool(_) | Value::Number(_)) => Ok(v.clone()),
        _ => Err(format!("Configuration field '{key}' must contain a number")),
    }
}
pub fn _find_configured_model<'a>(name: &str, providers: &'a [Value]) -> Option<&'a Value> {
    let target = fold(name.trim());
    _configured_models(providers).find(|m| {
        target == fold(field(m, "id").trim()) || target == fold(field(m, "display_name").trim())
    })
}
pub fn _find_model_definition(name: &str) -> Option<&'static ModelDefinition> {
    let target = fold(name.trim());
    MODEL_DEFINITIONS.iter().find(|m| {
        fold(m.display_name) == target || m.identifiers.iter().any(|id| fold(id) == target)
    })
}
pub fn model_group(name: &str) -> &'static str {
    let n = fold(name);
    MODEL_GROUPS
        .iter()
        .find_map(|&(group, aliases)| aliases.iter().any(|a| n.contains(a)).then_some(group))
        .unwrap_or("other")
}
pub fn model_group_order(group: &str) -> usize {
    MODEL_GROUPS
        .iter()
        .position(|&(k, _)| k == group)
        .unwrap_or(MODEL_GROUPS.len())
}
/// Legacy context fallback; per-provider contexts are read by the statistics adapter.
pub fn get_context_limit(_model: &str, _providers: &[Value]) -> i64 {
    DEFAULT_CONTEXT_LIMIT
}
fn is_short_number(s: &str) -> bool {
    // Accept decimal digits and Unicode Numeric_Type=Digit characters.
    // char::is_numeric also admits Roman numerals and fractions, which
    // incorrectly introduces decimal points into model display names.
    use unicode_general_category::{get_general_category, GeneralCategory::DecimalNumber};
    !s.is_empty()
        && s.chars().count() <= 2
        && s.chars().all(|c| {
            get_general_category(c) == DecimalNumber
                || matches!(c as u32,
                    0xb2..=0xb3 | 0xb9 | 0x1369..=0x1371 | 0x19da |
                    0x2070 | 0x2074..=0x2079 | 0x2080..=0x2089 |
                    0x2460..=0x2468 | 0x2474..=0x247c | 0x2488..=0x2490 |
                    0x24ea | 0x24f5..=0x24fd | 0x24ff |
                    0x2776..=0x277e | 0x2780..=0x2788 | 0x278a..=0x2792 |
                    0x10a40..=0x10a43 | 0x10e60..=0x10e68 |
                    0x11052..=0x1105a | 0x1f100..=0x1f10a
                )
        })
}
pub fn normalize_model_name(model_id: &str) -> String {
    let parts: Vec<_> = model_id
        .rsplit('/')
        .next()
        .unwrap_or("")
        .split('-')
        .collect();
    let mut result = String::new();
    for (i, &part) in parts.iter().enumerate() {
        if part.is_empty() {
            continue;
        }
        let token = if matches!(fold(part).as_str(), "ai" | "gpt" | "oss" | "tts") {
            part.to_uppercase()
        } else {
            let mut chars = part.chars();
            let ch = chars.next().unwrap();
            format!("{}{}", ch.to_uppercase(), chars.as_str())
        };
        if !result.is_empty() {
            result.push(
                if i > 0 && is_short_number(parts[i - 1]) && is_short_number(part) {
                    '.'
                } else {
                    ' '
                },
            );
        }
        result.push_str(&token);
    }
    result
}
pub fn resolve_model(name: &str, providers: &[Value]) -> Option<String> {
    let query = name.trim();
    if query.is_empty() {
        return None;
    }
    if let Some(m) = _find_configured_model(query, providers) {
        return Some(field(m, "id"));
    }
    if let Some(m) = _find_model_definition(query) {
        return Some(m.display_name.into());
    }
    let mut candidates = Vec::new();
    for model in _configured_models(providers) {
        let id = field(model, "id").trim().to_owned();
        let display = field(model, "display_name").trim().to_owned();
        candidates.push((vec![id.clone(), display], id));
    }
    for m in MODEL_DEFINITIONS {
        let mut names = vec![m.display_name.to_owned()];
        names.extend(m.identifiers.iter().map(|s| s.to_string()));
        candidates.push((names, m.display_name.into()));
    }
    let uniq = |pred: &dyn Fn(&str) -> bool| {
        let matches: HashSet<_> = candidates
            .iter()
            .filter(|(names, _)| names.iter().any(|n| pred(n)))
            .map(|(_, result)| result.clone())
            .collect();
        if matches.len() == 1 {
            matches.into_iter().next()
        } else {
            None
        }
    };
    let q = fold(query);
    if let Some(only) = uniq(&|s| fold(s).contains(&q)) {
        return Some(only);
    }
    let norm = _normalize_search_value(query);
    uniq(&|s| _normalize_search_value(s) == norm)
}
pub fn list_models(providers: &[Value]) -> Vec<String> {
    let mut names: BTreeSet<_> = MODEL_DEFINITIONS
        .iter()
        .map(|m| m.display_name.to_owned())
        .collect();
    for model in _configured_models(providers) {
        let d = field(model, "display_name");
        let id = field(model, "id");
        let name = if d.trim().is_empty() {
            id.trim()
        } else {
            d.trim()
        };
        if !name.is_empty() {
            names.insert(name.into());
        }
    }
    let mut names: Vec<_> = names.into_iter().collect();
    names.sort_by_cached_key(|s| fold(s));
    names
}
/// Return only the bundled fallback prices, independent of configured providers.
pub fn get_pricing(model: &str, _providers: &[Value]) -> (f64, f64) {
    _find_model_definition(model)
        .map(|m| (m.pricing.input_price, m.pricing.output_price))
        .unwrap_or((0.0, 0.0))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn fallback_metadata_preserves_every_catalog_name_and_ignores_provider_overrides() {
        let providers = [json!({"models":[
            {"id":"gpt-6.3-astra","context_window":4096,"input_price":42.0,"output_price":77.0},
            {"id":"local-only","context_window":128_000,"input_price":1.0,"output_price":2.0}
        ]})];
        for definition in MODEL_DEFINITIONS {
            let name_and_aliases = std::iter::once(definition.display_name)
                .chain(definition.identifiers.iter().copied());
            for name in name_and_aliases {
                let query = format!(" {} ", name.to_uppercase());
                assert_eq!(
                    get_context_limit(&query, &providers),
                    DEFAULT_CONTEXT_LIMIT,
                    "{name}"
                );
                assert_eq!(
                    get_pricing(&query, &providers),
                    (
                        definition.pricing.input_price,
                        definition.pricing.output_price
                    ),
                    "{name}"
                );
            }
        }
        assert_eq!(
            get_context_limit("local-only", &providers),
            DEFAULT_CONTEXT_LIMIT
        );
        assert_eq!(get_pricing("local-only", &providers), (0.0, 0.0));
    }

    #[test]
    fn fallback_lookup_keeps_source_order_and_configured_name_resolution() {
        let providers = [
            json!({"models":[{"id":"mine","display_name":"GPT-6.3 Astra","context_window":999,"input_price":42.0}]}),
        ];
        assert_eq!(
            resolve_model(" GPT-6.3 ASTRA ", &providers).as_deref(),
            Some("mine")
        );
        assert_eq!(
            resolve_model("gpt6.3astra", &[]).as_deref(),
            Some("GPT-6.3 Astra")
        );
        assert_eq!(resolve_model("GPT", &[]), None);
        assert_eq!(get_context_limit("mine", &providers), DEFAULT_CONTEXT_LIMIT);
        assert_eq!(get_pricing("mine", &providers), (0., 0.));
        assert_eq!(get_pricing("gpt-6.3-astra", &[]), (8., 40.));
        assert_eq!(normalize_model_name("ns/gpt-4-1-oss"), "GPT 4.1 OSS");
        assert_eq!(normalize_model_name("ns/test-Ⅳ-2"), "Test Ⅳ 2");
        assert_eq!(normalize_model_name("ns/test-½-1"), "Test ½ 1");
        assert_eq!(normalize_model_name("ns/test-٤-２"), "Test ٤.２");
        assert_eq!(normalize_model_name("ns/test-²-2"), "Test ².2");
        assert_eq!(model_group("Moonshot-Pro"), "kimi");
        assert_eq!(MODEL_DEFINITIONS.len(), 33);
    }
}
