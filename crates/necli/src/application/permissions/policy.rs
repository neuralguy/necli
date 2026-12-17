use crate::core::models::permission::{PermissionDecision, PermissionRequest};
use crate::core::ports::permission::PermissionPolicy;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

type Decision<'a> = Pin<Box<dyn Future<Output = PermissionDecision> + Send + 'a>>;

#[derive(Default)]
pub struct AllowAllPermissionPolicy;

impl PermissionPolicy for AllowAllPermissionPolicy {
    fn decide(&self, _request: PermissionRequest) -> Decision<'_> {
        Box::pin(async {
            PermissionDecision {
                allowed: true,
                reason: String::new(),
            }
        })
    }
}

pub struct ConfiguredPermissionPolicy {
    pub decision_lookup: Arc<dyn Fn(&str) -> String + Send + Sync>,
    pub confirmation_policy: Arc<dyn PermissionPolicy>,
}

impl PermissionPolicy for ConfiguredPermissionPolicy {
    fn decide(&self, request: PermissionRequest) -> Decision<'_> {
        Box::pin(async move {
            match (self.decision_lookup)(&request.operation).as_str() {
                "deny" => PermissionDecision {
                    allowed: false,
                    reason: format!("Tool '{}' is blocked by permission settings (deny). Manage via: /permissions", request.operation),
                },
                "allow" => PermissionDecision { allowed: true, reason: String::new() },
                _ => self.confirmation_policy.decide(request).await,
            }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn denial_precedes_fallback() {
        futures::executor::block_on(async {
            let policy = ConfiguredPermissionPolicy {
                decision_lookup: Arc::new(|op| if op == "blocked" { "deny" } else { "ask" }.into()),
                confirmation_policy: Arc::new(AllowAllPermissionPolicy),
            };
            let r = policy
                .decide(PermissionRequest {
                    operation: "blocked".into(),
                    ..Default::default()
                })
                .await;
            assert!(!r.allowed);
            assert!(r.reason.contains("'blocked'"));
            assert!(policy.decide(PermissionRequest::default()).await.allowed);
        });
    }
}
