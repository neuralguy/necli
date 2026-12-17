use serde::{Deserialize, Serialize};

/// Describe a poll question and its options
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PollStep {
    pub question: String,
    pub options: Vec<String>,
    pub multiple: bool,
}

/// Group poll steps into a request
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PollRequest {
    pub steps: Vec<PollStep>,
}

/// Record selections for a poll question
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PollAnswer {
    pub question: String,
    pub selections: Vec<String>,
}
