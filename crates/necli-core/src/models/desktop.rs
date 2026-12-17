use serde::{Deserialize, Serialize};

/// Store PNG screenshot bytes and pixel dimensions
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct DesktopScreenshot {
    pub png: Vec<u8>,
    pub width: i64,
    pub height: i64,
}

/// Represent a failed desktop operation independently of the backend.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DesktopOperationError(pub String);
impl std::fmt::Display for DesktopOperationError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for DesktopOperationError {}
impl From<String> for DesktopOperationError {
    fn from(message: String) -> Self {
        Self(message)
    }
}
