/// Provides the base class for agent application errors
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AgentError(pub String);
impl std::fmt::Display for AgentError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for AgentError {}
impl From<String> for AgentError {
    fn from(message: String) -> Self {
        Self(message)
    }
}

/// Signals an invalid agent-turn state transition
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TurnStateError(pub String);
impl std::fmt::Display for TurnStateError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for TurnStateError {}
impl From<String> for TurnStateError {
    fn from(message: String) -> Self {
        Self(message)
    }
}

impl From<TurnStateError> for AgentError {
    fn from(error: TurnStateError) -> AgentError {
        AgentError(error.0)
    }
}
