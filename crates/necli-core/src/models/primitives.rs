use serde::{Deserialize, Serialize};
pub use serde_json::Value as JsonValue;
pub type JsonMap = serde_json::Map<String, JsonValue>;

/// One scalar value from the recursive JSON domain.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum Primitive {
    String(String),
    Integer(i64),
    Float(f64),
    Bool(bool),
    Null,
}
