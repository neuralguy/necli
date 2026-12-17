use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};

/// Records a resource operation and optional range
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ResourceEffect {
    /// Literal['read', 'create', 'modify', 'delete', 'network_read', 'external_write', 'process', 'unknown']
    pub kind: String,
    pub resource: String,
    pub start: Option<i64>,
    pub end: Option<i64>,
    pub metadata: JsonMap,
}

/// Identifies an output artifact
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ArtifactRef {
    pub kind: String,
    pub path: String,
    pub summary: String,
}

/// Carries tool execution timing and retry counts
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolMetrics {
    pub elapsed: f64,
    pub retries: i64,
}

/// Names the context retention policies
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default, Serialize, Deserialize)]
pub enum ContextRetention {
    #[default]
    #[serde(rename = "normal")]
    Normal,
    #[serde(rename = "persistent")]
    Persistent,
    #[serde(rename = "ephemeral")]
    Ephemeral,
}

impl ContextRetention {
    pub const NORMAL: Self = Self::Normal;
    pub const PERSISTENT: Self = Self::Persistent;
    pub const EPHEMERAL: Self = Self::Ephemeral;
    pub const fn as_str(self) -> &'static str {
        self.value()
    }
    pub const fn value(self) -> &'static str {
        match self {
            Self::Normal => "normal",
            Self::Persistent => "persistent",
            Self::Ephemeral => "ephemeral",
        }
    }
}

impl std::str::FromStr for ContextRetention {
    type Err = String;
    fn from_str(value: &str) -> Result<Self, String> {
        match value {
            "normal" => Ok(Self::Normal),
            "persistent" => Ok(Self::Persistent),
            "ephemeral" => Ok(Self::Ephemeral),
            _ => Err(format!("{value:?} is not a valid ContextRetention")),
        }
    }
}
impl std::fmt::Display for ContextRetention {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.value())
    }
}
