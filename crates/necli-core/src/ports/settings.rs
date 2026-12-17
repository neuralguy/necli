use crate::models::primitives::JsonMap;
use crate::models::primitives::JsonValue;

/// Expose configured values without exposing storage
pub trait SettingsPort: Send + Sync {
    /// Read a configured value or the supplied default
    /// Defaults: default=None
    fn get(&self, key: &str, default: JsonValue) -> JsonValue;
    /// Persist one configured value
    fn set_value(&self, key: &str, value: JsonValue) -> Result<(), String>;
    /// Persist a group of related configuration values together
    fn set_values(&self, values: JsonMap) -> Result<(), String>;
}
