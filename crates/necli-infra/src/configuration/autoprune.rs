use super::super::persistence::settings_store as settings;
use crate::core::models::providers::ModelCapabilities;
use serde_json::{json, Value};

pub const PROFILES: [&str; 2] = ["all", "no_cache"];

pub fn enabled() -> bool {
    settings::get("autoprune_enabled", Value::Bool(true))
        .as_bool()
        .unwrap_or(false)
}

pub fn feature_profile(key: &str) -> String {
    feature_profile_with(key, settings::get)
}
fn feature_profile_with(key: &str, get: impl Fn(&str, Value) -> Value) -> String {
    let legacy = get("autoprune_mode", json!("all"));
    let profile = get(&format!("{key}_mode"), legacy)
        .as_str()
        .unwrap_or_default()
        .to_lowercase();
    if PROFILES.contains(&profile.as_str()) {
        profile
    } else {
        "all".into()
    }
}

pub fn profile_key(profile: &str, key: &str) -> Result<String, String> {
    if !PROFILES.contains(&profile) {
        return Err(format!("unknown autoprune profile: {profile}"));
    }
    Ok(format!(
        "autoprune_{profile}_{}",
        key.strip_prefix("autoprune_").unwrap_or(key)
    ))
}

pub fn profile_get(profile: &str, key: &str, default: Value) -> Result<Value, String> {
    let specific_key = profile_key(profile, key)?;
    if settings::get(&specific_key, Value::Null).is_null() {
        return Ok(settings::get(key, default));
    }
    Ok(settings::get(&specific_key, default))
}

pub fn profile_applies_to_model(key: &str, capabilities: Option<&ModelCapabilities>) -> bool {
    profile_applies_to_model_with(key, capabilities, settings::get)
}
pub fn profile_applies_to_model_with(
    key: &str,
    capabilities: Option<&ModelCapabilities>,
    get: impl Fn(&str, Value) -> Value,
) -> bool {
    if !get("autoprune_enabled", Value::Bool(true))
        .as_bool()
        .unwrap_or(false)
        || capabilities.is_none()
    {
        return false;
    }
    feature_profile_with(key, get) == "all" || capabilities.unwrap().prompt_cache.value() == "none"
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stored_keys() {
        assert_eq!(
            profile_key("all", "autoprune_compress").unwrap(),
            "autoprune_all_compress"
        );
        assert_eq!(
            profile_key("no_cache", "fold").unwrap(),
            "autoprune_no_cache_fold"
        );
        assert_eq!(
            profile_key("none", "x").unwrap_err(),
            "unknown autoprune profile: none"
        );
    }
}
