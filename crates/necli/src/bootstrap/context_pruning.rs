use crate::{
    application::{
        context_pruner::PruneOptions, conversation::SharedApiSession,
        model_invocation::PruneOptionsFactory,
    },
    core::{
        model_mapper::{value_text, truthy},
        models::providers::{ModelCapabilities, PromptCacheCapability},
        ports::settings::SettingsPort,
    },
};
use serde_json::Value;
use std::sync::Arc;

fn applies(
    settings: &dyn SettingsPort,
    key: &str,
    capabilities: Option<&ModelCapabilities>,
) -> (bool, String) {
    let shared = settings.get("autoprune_mode", "all".into());
    let mut profile = value_text(&settings.get(&format!("{key}_mode"), shared)).to_lowercase();
    if !matches!(profile.as_str(), "all" | "no_cache") {
        profile = "all".into();
    }
    let eligible = profile == "all"
        || capabilities.is_some_and(|c| c.prompt_cache == PromptCacheCapability::NONE);
    (eligible, profile)
}

fn profile_value(settings: &dyn SettingsPort, profile: &str, key: &str, default: Value) -> Value {
    let shared = settings.get(key, default);
    let suffix = key.strip_prefix("autoprune_").unwrap_or(key);
    settings.get(&format!("autoprune_{profile}_{suffix}"), shared)
}

fn as_int(v: Value) -> i64 {
    match v {
        Value::Bool(v) => i64::from(v),
        Value::Number(v) => v
            .as_i64()
            .unwrap_or_else(|| v.as_f64().unwrap_or(0.0).trunc() as i64),
        Value::String(v) => v.trim().parse().unwrap_or(0),
        _ => 0,
    }
}

pub fn prune_options(
    settings: &dyn SettingsPort,
    capabilities: Option<&ModelCapabilities>,
    estimated_tokens: i64,
) -> Option<PruneOptions> {
    if !truthy(&settings.get("autoprune_enabled", true.into())) {
        return None;
    }
    let (eligible, dedup_profile) = applies(settings, "autoprune_file_dedup", capabilities);
    let dedup = eligible
        && truthy(&profile_value(
            settings,
            &dedup_profile,
            "autoprune_file_dedup",
            true.into(),
        ));
    let (eligible, fold_profile) = applies(settings, "autoprune_tool_folding", capabilities);
    let folding = eligible
        && truthy(&profile_value(
            settings,
            &fold_profile,
            "autoprune_tool_folding",
            true.into(),
        ));
    let (eligible, compact_profile) =
        applies(settings, "autoprune_context_compaction", capabilities);
    let compaction = eligible
        && truthy(&profile_value(
            settings,
            &compact_profile,
            "autoprune_context_compaction",
            true.into(),
        ));
    if !dedup && !folding && !compaction {
        return None;
    }
    let minimum = as_int(profile_value(
        settings,
        &compact_profile,
        "autoprune_min_context_tokens",
        100_000.into(),
    ))
    .max(1);
    let recent = as_int(profile_value(
        settings,
        &compact_profile,
        "autoprune_keep_recent_rounds",
        10.into(),
    ))
    .max(0);
    Some(PruneOptions {
        age_eviction: compaction && estimated_tokens >= minimum,
        tool_fold_rounds: if folding {
            as_int(profile_value(
                settings,
                &fold_profile,
                "autoprune_tool_fold_rounds",
                5.into(),
            ))
            .max(1)
        } else {
            0
        },
        enable_range_dedup: dedup,
        keep_recent_rounds: recent,
        min_context_tokens: minimum,
    })
}

pub fn make_prune_options(
    settings: Arc<dyn SettingsPort>,
    session: SharedApiSession,
) -> PruneOptionsFactory {
    Arc::new(move |capabilities| {
        let estimated_tokens = (session
            .lock()
            .messages
            .iter()
            .map(|message| value_text(&message.content).chars().count())
            .sum::<usize>()
            / 4) as i64;
        prune_options(settings.as_ref(), Some(capabilities), estimated_tokens)
    })
}
