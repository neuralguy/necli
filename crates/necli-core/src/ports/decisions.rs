use crate::models::decisions::DecisionError;
use crate::models::decisions::DecisionImage;
use crate::models::decisions::DecisionQuestion;
use crate::models::decisions::DecisionResult;
use crate::models::decisions::DecisionState;
use indexmap::IndexMap;
use std::future::Future;
use std::pin::Pin;

pub const SUBQ_API_KEY_SETTING: &str = "subq_api_key";

/// Evaluate caller-supplied state without choosing what the application does next
pub trait DecisionService: Send + Sync {
    /// Report whether credentials are present without contacting the service
    fn is_configured(&self) -> bool;
    /// Evaluate named questions together or raise a decision error
    /// Defaults: images=()
    fn decide(
        &self,
        state: DecisionState,
        questions: IndexMap<String, DecisionQuestion>,
        images: Vec<DecisionImage>,
    ) -> Pin<Box<dyn Future<Output = Result<DecisionResult, DecisionError>> + Send + '_>>;
}
