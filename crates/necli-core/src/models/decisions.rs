use super::primitives::JsonMap;
pub use super::primitives::JsonValue;
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};

/// Ask for the probability that a condition holds
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct YesNoQuestion {
    pub instructions: String,
    #[serde(default)]
    pub yes: JsonValue,
    #[serde(default)]
    pub no: JsonValue,
}

/// Ask which named option fits best, optionally describing each option
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct ChoiceQuestion {
    pub instructions: String,
    pub options: JsonMap,
}

/// Ask for a score over ordered levels from lowest to highest
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct ScoreQuestion {
    pub instructions: String,
    pub levels: Vec<JsonValue>,
}

/// Attach image bytes explicitly to the state being evaluated
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct DecisionImage {
    /// Literal['image/png', 'image/jpeg', 'image/webp']
    pub media_type: String,
    pub data: Vec<u8>,
}

/// Report the probability of a yes answer without applying a threshold
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct YesNoAnswer {
    pub probability: f64,
}

/// Report the selected option, distribution and model confidence
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct ChoiceAnswer {
    pub choice: String,
    pub probabilities: IndexMap<String, f64>,
    pub confidence: f64,
}

/// Report the weighted score, level descriptions, distribution and confidence
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct ScoreAnswer {
    pub score: f64,
    pub legend: JsonMap,
    pub probabilities: IndexMap<String, f64>,
    pub confidence: f64,
}

/// Return answers by question name with model and input usage metadata
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
pub struct DecisionResult {
    pub answers: IndexMap<String, DecisionAnswer>,
    pub model: String,
    pub input_tokens: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum DecisionState {
    Text(String),
    Object(JsonMap),
    List(Vec<JsonValue>),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum DecisionQuestion {
    Choice(ChoiceQuestion),
    Score(ScoreQuestion),
    YesNo(YesNoQuestion),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum DecisionAnswer {
    YesNo(YesNoAnswer),
    Choice(ChoiceAnswer),
    Score(ScoreAnswer),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecisionError {
    pub message: String,
    pub status_code: Option<i64>,
}
impl DecisionError {
    pub fn new(message: impl Into<String>, status_code: Option<i64>) -> Self {
        Self {
            message: message.into(),
            status_code,
        }
    }
}
impl std::fmt::Display for DecisionError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}
impl std::error::Error for DecisionError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecisionNotConfigured(pub DecisionError);
impl DecisionNotConfigured {
    pub fn new(message: impl Into<String>, status_code: Option<i64>) -> Self {
        Self(DecisionError::new(message, status_code))
    }
}
impl std::ops::Deref for DecisionNotConfigured {
    type Target = DecisionError;
    fn deref(&self) -> &DecisionError {
        &self.0
    }
}
impl std::fmt::Display for DecisionNotConfigured {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}
impl std::error::Error for DecisionNotConfigured {}
impl From<DecisionNotConfigured> for DecisionError {
    fn from(value: DecisionNotConfigured) -> Self {
        value.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn question_and_answer_variants_match_their_required_fields() {
        assert!(matches!(
            serde_json::from_value::<DecisionQuestion>(json!({"instructions":"p"})),
            Ok(DecisionQuestion::YesNo(_))
        ));
        assert!(matches!(
            serde_json::from_value::<DecisionQuestion>(json!({"instructions":"p","options":{}})),
            Ok(DecisionQuestion::Choice(_))
        ));
        assert!(matches!(
            serde_json::from_value::<DecisionQuestion>(json!({"instructions":"p","levels":[]})),
            Ok(DecisionQuestion::Score(_))
        ));
        assert!(matches!(
            serde_json::from_value::<DecisionAnswer>(
                json!({"choice":"a","probabilities":{"a":1.0},"confidence":1.0})
            ),
            Ok(DecisionAnswer::Choice(_))
        ));
    }
}
