use serde::{Deserialize, Serialize};

/// Describe an available remote revision without infrastructure dependencies.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct UpdateInfo {
    pub available: bool,
    pub branch: String,
    pub remote_sha: String,
    pub commits: Vec<String>,
}
