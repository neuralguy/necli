use super::super::{configuration::paths::HOOKS_FILE, plugins::FilesystemPluginManager};
use super::schema::{HookMatcher, HookSpec};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::Value;
use std::{fs, time::SystemTime};

pub type HookConfiguration = IndexMap<String, Vec<HookMatcher>>;
static CACHE: Mutex<Option<(SystemTime, HookConfiguration)>> = Mutex::new(None);

pub fn _normalize_event_value(raw: &Value) -> Vec<HookMatcher> {
    let Some(entries) = raw.as_array() else {
        return Vec::new();
    };
    let mut matchers = Vec::new();
    let mut flat = Vec::new();
    for item in entries.iter().filter_map(Value::as_object) {
        if item.contains_key("hooks") {
            match HookMatcher::from_dict(item) {
                Ok(m) => matchers.push(m),
                Err(err) => log::warn!("Skipping invalid hook matcher: {err}"),
            }
        } else if ["type", "command", "url"]
            .iter()
            .any(|k| item.contains_key(*k))
        {
            match HookSpec::from_dict(item) {
                Ok(s) => flat.push(s),
                Err(err) => log::warn!("Skipping invalid hook: {err}"),
            }
        }
    }
    if !flat.is_empty() {
        matchers.push(HookMatcher {
            matcher: "*".into(),
            hooks: flat,
        });
    }
    matchers
}

fn _load_user_hooks() -> HookConfiguration {
    let mut cache = CACHE.lock();
    let Ok(mtime) = fs::metadata(&*HOOKS_FILE).and_then(|m| m.modified()) else {
        *cache = None;
        return HookConfiguration::new();
    };
    if let Some((stamp, values)) = &*cache {
        if mtime == *stamp {
            return values.clone();
        }
    }
    let mut result = HookConfiguration::new();
    match fs::read(&*HOOKS_FILE)
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).map_err(Into::into))
    {
        Err(err) => log::warn!(
            "Hook configuration load failed for {}: {err}",
            HOOKS_FILE.display()
        ),
        Ok(Value::Object(data)) => {
            let events = data
                .get("hooks")
                .and_then(Value::as_object)
                .unwrap_or(&data);
            for (event, raw) in events {
                if !matches!(
                    event.as_str(),
                    "PreToolUse" | "PostToolUse" | "UserPromptSubmit" | "Stop"
                ) {
                    continue;
                }
                let matchers = _normalize_event_value(raw);
                if !matchers.is_empty() {
                    result.insert(event.clone(), matchers);
                }
            }
        }
        _ => {}
    }
    *cache = Some((mtime, result.clone()));
    result
}

pub fn load_hooks() -> Result<HookConfiguration, String> {
    let mut result = _load_user_hooks();
    for (event, raw) in FilesystemPluginManager::default().hooks()? {
        result
            .entry(event)
            .or_default()
            .extend(_normalize_event_value(&raw));
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn flat_comes_after_groups_invalid_hooks_are_skipped() {
        let parsed = _normalize_event_value(
            &json!([null,{"type":"unknown"},{"command":"a","timeout":-1},{"matcher":"m","hooks":[{"type":"http","url":"https://example.org","headers":{"A":true}}]}]),
        );
        assert_eq!(parsed.len(), 2);
        assert_eq!(parsed[0].matcher, "m");
        assert_eq!(parsed[0].hooks[0].headers["A"], "True");
        assert_eq!(parsed[1].hooks[0].timeout, 30.);
    }
}
