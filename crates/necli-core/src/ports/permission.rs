use crate::models::permission::PermissionDecision;
use crate::models::permission::PermissionRequest;
use std::future::Future;
use std::pin::Pin;

/// Defines asynchronous permission decisions
pub trait PermissionPolicy: Send + Sync {
    /// Evaluates a permission request
    fn decide(
        &self,
        request: PermissionRequest,
    ) -> Pin<Box<dyn Future<Output = PermissionDecision> + Send + '_>>;
    /// Propagate policy failures separately from a denied decision.
    fn try_decide<'a>(
        &'a self,
        request: PermissionRequest,
    ) -> Pin<Box<dyn Future<Output = Result<PermissionDecision, String>> + Send + 'a>> {
        Box::pin(async move { Ok(self.decide(request).await) })
    }
}
