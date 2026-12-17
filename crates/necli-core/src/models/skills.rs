use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Describe a discoverable skill
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SkillSummary {
    pub name: String,
    pub description: String,
    pub path: String,
}

/// Describe one parsed skill with its instruction body
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SkillInfo {
    pub name: String,
    pub description: String,
    pub path: PathBuf,
    pub body: String,
}
