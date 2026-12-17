use serde::{Deserialize, Serialize};

/// Names the operating modes selected when an agent run is created
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default, Serialize, Deserialize)]
pub enum AgentMode {
    #[default]
    #[serde(rename = "agent")]
    Agent,
    #[serde(rename = "planning")]
    Planning,
    #[serde(rename = "swarm")]
    Swarm,
}

impl AgentMode {
    pub const AGENT: Self = Self::Agent;
    pub const PLANNING: Self = Self::Planning;
    pub const SWARM: Self = Self::Swarm;
    pub const fn as_str(self) -> &'static str {
        self.value()
    }
    pub const fn value(self) -> &'static str {
        match self {
            Self::Agent => "agent",
            Self::Planning => "planning",
            Self::Swarm => "swarm",
        }
    }
}

impl std::str::FromStr for AgentMode {
    type Err = String;
    fn from_str(value: &str) -> Result<Self, String> {
        match value {
            "agent" => Ok(Self::Agent),
            "planning" => Ok(Self::Planning),
            "swarm" => Ok(Self::Swarm),
            _ => Err(format!("{value:?} is not a valid AgentMode")),
        }
    }
}
impl std::fmt::Display for AgentMode {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.value())
    }
}
