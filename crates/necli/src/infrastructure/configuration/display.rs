use crate::core::ports::{frontend_settings::DEFAULT_COMPACT_BLOCKS, settings::SettingsPort};
use serde_json::json;
use std::collections::{BTreeSet, HashSet};

fn _selected(settings: &dyn SettingsPort, key: &str, default: &[&str]) -> HashSet<String> {
    let value = settings.get(key, json!(default));
    let Some(items) = value.as_array() else {
        return default.iter().map(|s| s.to_string()).collect();
    };
    items
        .iter()
        .filter_map(|item| item.as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect()
}

pub fn get_full_blocks(settings: &dyn SettingsPort, compact: bool) -> HashSet<String> {
    if compact {
        _selected(
            settings,
            "display_full_blocks_compact",
            &DEFAULT_COMPACT_BLOCKS,
        )
    } else {
        _selected(settings, "display_full_blocks_full", &["*"])
    }
}

pub fn is_block_full(settings: &dyn SettingsPort, block_name: &str, compact: bool) -> bool {
    let selected = get_full_blocks(settings, compact);
    selected.contains("*") || selected.contains(block_name.trim())
}

pub fn set_full_blocks<S: AsRef<str>>(
    settings: &dyn SettingsPort,
    compact: bool,
    blocks: impl IntoIterator<Item = S>,
) -> Result<(), String> {
    let key = if compact {
        "display_full_blocks_compact"
    } else {
        "display_full_blocks_full"
    };
    let sorted: BTreeSet<_> = blocks
        .into_iter()
        .map(|s| s.as_ref().trim().to_owned())
        .filter(|s| !s.is_empty())
        .collect();
    settings.set_value(key, json!(sorted))
}
