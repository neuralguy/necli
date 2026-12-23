use crate::core::models::workspace::AgentPreset;

pub fn validate_preset(preset: AgentPreset) -> Result<AgentPreset, String> {
    if !matches!(preset.base.as_str(), "scout" | "implement" | "verify") {
        return Err(format!("Unknown base role: {}", preset.base));
    }
    if matches!(
        preset.name.as_str(),
        "scout" | "implement" | "verify" | "merge"
    ) {
        return Err(format!("System role is read-only: {}", preset.name));
    }
    Ok(preset)
}
