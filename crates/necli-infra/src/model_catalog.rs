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
    define!("GPT-6.2 Astra", ["gpt-6.2-astra"], 8.0, 40.0),
    define!("GPT-6 Sol", ["gpt-6-sol"], 2.0, 10.0),
    define!("GPT-6.2 Cyber", ["gpt-6.2-cyber"], 40.0, 200.0),
    define!("GPT-5.6 Cyber", ["gpt-5.6-cyber"], 12.5, 75.0),
    define!("GPT Daybreak Red", ["gpt-daybreak-red-latest"], 12.5, 75.0),
    define!("GPT Daybreak Blue", ["gpt-daybreak-blue-latest"], 5.0, 30.0),
    define!(
        "GPT-6.3 Astra Healthcare",
        ["gpt-6.3-astra-healthcare"],
        8.0,
        40.0
    ),
    define!(
        "GPT-6.2 Astra Healthcare",
        ["gpt-6.2-astra-healthcare"],
        8.0,
        40.0
    ),
    define!(
        "GPT-6 Astra Healthcare",
        ["gpt-6-astra-healthcare"],
        10.0,
        50.0
    ),
    define!(
        "GPT-6.2 Sol Healthcare",
        ["gpt-6.2-sol-healthcare"],
        2.0,
        10.0
    ),
    define!(
        "GPT-6.1 Sol Healthcare",
        ["gpt-6.1-sol-healthcare"],
        2.0,
        10.0
    ),
    define!(
        "GPT-6.1 Terra Healthcare",
        ["gpt-6.1-terra-healthcare"],
        1.0,
        5.0
    ),
    define!("GPT-6 Luna Healthcare", ["gpt-6-luna-healthcare"], 0.1, 0.5),
    define!("GPT-6.2 Astra Pro", ["gpt-6.2-astra-pro"], 8.0, 40.0),
    define!("GPT-6 Astra Pro", ["gpt-6-astra-pro"], 10.0, 50.0),
    define!("GPT-6.2 Sol Pro", ["gpt-6.2-sol-pro"], 2.0, 10.0),
    define!("GPT-6.1 Sol Pro", ["gpt-6.1-sol-pro"], 2.0, 10.0),
    define!("GPT-6 Sol Pro", ["gpt-6-sol-pro"], 2.0, 10.0),
    define!("GPT-6.1 Terra Pro", ["gpt-6.1-terra-pro"], 1.0, 5.0),
    define!("GPT-6 Luna Pro", ["gpt-6-luna-pro"], 0.1, 0.5),
    define!("GPT-5.6 Sol Pro", ["gpt-5.6-sol-pro"], 5.0, 30.0),
    define!("GPT-5.6 Terra Pro", ["gpt-5.6-terra-pro"], 2.0, 12.0),
    define!("GPT-5.6 Luna Pro", ["gpt-5.6-luna-pro"], 0.2, 1.2),
    define!(
        "Claude Mythos 5.2",
        ["claude-mythos-5-2", "claude-mythos-5.2"],
        8.0,
        40.0
    ),
    define!(
        "Claude Mythos 5.1",
        ["claude-mythos-5-1", "claude-mythos-5.1"],
        10.0,
        50.0
    ),
    define!("Claude Mythos 5", ["claude-mythos-5"], 10.0, 50.0),
    define!(
        "Claude Fable 5.2",
        ["claude-fable-5-2", "claude-fable-5.2"],
        8.0,
        40.0
    ),
    define!(
        "Claude Fable 5.1",
        ["claude-fable-5-1", "claude-fable-5.1"],
        10.0,
        50.0
    ),
    define!(
        "Claude Opus 5.6",
        ["claude-opus-5-6", "claude-opus-5.6"],
        4.0,
        20.0
    ),
    define!(
        "Claude Opus 5.5",
        ["claude-opus-5-5", "claude-opus-5.5"],
        4.0,
        20.0
    ),
    define!(
        "Claude Sonnet 5.6",
        ["claude-sonnet-5-6", "claude-sonnet-5.6"],
        2.0,
        10.0
    ),
    define!(
        "Claude Sonnet 5.5",
        ["claude-sonnet-5-5", "claude-sonnet-5.5"],
        2.0,
        10.0
    ),
    define!(
        "Claude Haiku 5.5",
        ["claude-haiku-5-5", "claude-haiku-5.5"],
        0.1,
        0.5
    ),
    define!("Claude Fable 5", ["claude-fable-5"], 10.0, 50.0),
    define!("Claude Opus 5", ["claude-opus-5"], 5.0, 25.0),
    define!("Claude Sonnet 5", ["claude-sonnet-5"], 2.0, 10.0),
    define!(
        "Claude Haiku 4.5",
        ["claude-haiku-4-5-20251001", "claude-haiku-4-5"],
        1.0,
        5.0
    ),
    define!("Gemini 4 Argon", ["gemini-4-argon"], 4.0, 20.0),
    define!("Gemini 4 Hydrogen", ["gemini-4-hydrogen"], 1.5, 7.5),
    define!("Gemini 4 Neon", ["gemini-4-neon"], 3.0, 15.0),
    define!("Gemini 4 Carbon", ["gemini-4-carbon"], 4.0, 20.0),
    define!("Gemini Helium", ["gemini-helium"], 1.5, 7.5),
    define!("Gemini Flash Latest", ["gemini-flash-latest"], 1.5, 7.5),
    define!(
        "Gemini Flash-Lite Latest",
        ["gemini-flash-lite-latest"],
        0.3,
        2.5
    ),
    define!("Gemini 3.8 Flash", ["gemini-3.8-flash"], 1.5, 7.5),
    define!("Gemini Omni 1.2 Flash", ["gemini-omni-1.2-flash"], 1.5, 9.0),
    define!("Gemini Omni 1.1 Flash", ["gemini-omni-1.1-flash"], 1.5, 9.0),
    define!("Gemini Nano Banana 3", ["gemini-nano-banana-3"], 1.5, 7.5),
    define!(
        "Gemini Nano Banana 2.1",
        ["gemini-nano-banana-2.1"],
        1.5,
        7.5
    ),
    define!(
        "Gemini 3.1 Flash-Lite Image",
        ["gemini-3.1-flash-lite-image"],
        0.25,
        1.5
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
    define!("Grok 4.7", ["grok-4.7", "grok-4.7-latest"], 2.0, 6.0),
    define!("Grok 4.5", ["grok-4.5", "grok-4.5-latest"], 2.0, 6.0),
    define!("DeepSeek Flash", ["deepseek-flash"], 0.15, 0.6),
    define!(
        "DeepSeek V4 Flash Vision Exp",
        ["deepseek-v4-flash-vision-exp"],
        0.15,
        0.6
    ),
    define!(
        "DeepSeek V4 Flash 0731",
        ["deepseek-v4-flash-0731"],
        0.06,
        0.18
    ),
    define!("DeepSeek V4 Pro 0813", ["deepseek-v4-pro-0813"], 1.32, 3.96),
    define!("DeepSeek V4.1 Flash", ["deepseek-v4.1-flash"], 0.05, 0.24),
    define!(
        "DeepSeek V4.1 Flash 1017",
        ["deepseek-v4.1-flash-1017"],
        0.04,
        0.3
    ),
    define!(
        "DeepSeek V4.1 Flash 1214",
        ["deepseek-v4.1-flash-1214"],
        0.3,
        1.2
    ),
    define!("Kimi K3.2 Flash", ["kimi-k3.2-flash"], 0.3, 1.2),
    define!("Kimi K3.1 Pro Prime", ["kimi-k3.1-pro-prime"], 4.0, 20.0),
    define!("Kimi K3.1 Pro", ["kimi-k3.1-pro"], 2.0, 10.0),
    define!(
        "Kimi K3.1 Pro Highspeed",
        ["kimi-k3.1-pro-highspeed"],
        4.0,
        20.0
    ),
    define!("Qwen 4 Max", ["qwen4-max"], 1.413, 4.24),
    define!("Qwen 4 35B A3B", ["qwen4-35b-a3b"], 0.06, 0.36),
    define!("Qwen 3.8 Omni Flash", ["qwen3.8-omni-flash"], 0.15, 0.47),
    define!("Qwen 3.8 Max Prime", ["qwen3.8-max-prime"], 4.0, 12.0),
    define!("Qwen 3.8 Max 0902", ["qwen3.8-max-0902"], 2.0, 6.0),
    define!("Qwen 3.8 27B", ["qwen3.8-27b"], 0.06, 1.96),
    define!("Qwen 3.8 2.4T A95B", ["qwen3.8-2.4t-a95b"], 2.0, 6.0),
    define!("Qwen 3.7 Flash", ["qwen3.7-flash"], 0.03, 0.13),
    define!("GLM 5.4", ["glm-5.4"], 1.4, 4.4),
    define!("GLM 5.3 Prime", ["glm-5.3-prime"], 1.68, 5.28),
    define!("GLM 5.3 FlashX", ["glm-5.3-flashx"], 0.37, 1.25),
    define!("GLM 5.3 FlashX Legal", ["glm-5.3-flashx-legal"], 0.37, 1.25),
    define!(
        "Meta Muse Wonder 1.0",
        ["muse-wonder-1.0", "muse-wonder"],
        4.0,
        20.0
    ),
    define!(
        "Meta Muse Ember 1.0",
        ["muse-ember-1.0", "muse-ember"],
        0.1,
        0.5
    ),
    define!("Meta Muse Ember 1.1", ["muse-ember-1.1"], 0.07, 0.35),
    define!("Meta Muse Spark 1.1", ["muse-spark-1.1"], 1.25, 4.25),
    define!("Meta Muse Spark 1.2", ["muse-spark-1.2"], 1.25, 4.25),
    define!("Meta Muse Spark 1.3", ["muse-spark-1.3"], 1.25, 4.25),
    define!("Meta Muse Spark Open", ["muse-spark-open"], 1.25, 4.25),
    define!("Meta Muse Glimmer 30B", ["muse-glimmer-30b"], 0.3, 1.2),
    define!("Meta Muse Glimmer 1.5", ["muse-glimmer-1.5"], 0.3, 1.2),
    define!("Llama 4 Maverick", ["llama-4-maverick"], 0.35, 1.0),
    define!("Llama 4 Scout", ["llama-4-scout"], 0.1, 0.3),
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
    ("meta", &["llama", "muse"]),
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
    let target = name.trim().rsplit('/').next()?;
    MODEL_DEFINITIONS.iter().find(|m| {
        m.display_name.eq_ignore_ascii_case(target)
            || m.identifiers
                .iter()
                .any(|id| id.eq_ignore_ascii_case(target))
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
        assert_eq!(model_group("meta/muse-ember"), "meta");
    }

    #[test]
    fn provider_paths_match_exact_model_ids_without_pricing_unknown_variants() {
        for (id, rates) in [
            ("anthropic/claude-opus-5.6", (4., 20.)),
            ("openai/gpt-6.2-astra", (8., 40.)),
            ("x-ai/grok-4.7", (2., 6.)),
            ("models/gemini-4-neon", (3., 15.)),
            ("deepseek/deepseek-v4.1-flash", (0.05, 0.24)),
            ("moonshotai/kimi-k3.2-flash", (0.3, 1.2)),
            ("z-ai/GLM-5.4", (1.4, 4.4)),
            ("qwen/qwen4-max", (1.413, 4.24)),
            ("meta/muse-ember-1.1", (0.07, 0.35)),
        ] {
            assert_eq!(get_pricing(id, &[]), rates, "{id}");
        }
        assert_eq!(_find_model_definition("z-ai/glm-5.3:free"), None);
        assert_eq!(_find_model_definition("unknown/gpt-6.2-astra-custom"), None);
    }
}
