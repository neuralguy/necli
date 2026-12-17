use crate::{
    application::permissions::policy::ConfiguredPermissionPolicy,
    core::{
        models::permission::{PermissionDecision, PermissionRequest},
        ports::{frontend_settings::PermissionSettings, permission::PermissionPolicy},
    },
};
use futures::future::BoxFuture;
use std::sync::Arc;

/// Resolve configured decisions through narrow injected ports.
pub struct ConfigPermissionPolicy {
    policy: ConfiguredPermissionPolicy,
}
impl ConfigPermissionPolicy {
    pub fn new(
        permissions: Arc<dyn PermissionSettings>,
        confirmation: Arc<dyn PermissionPolicy>,
    ) -> Self {
        Self {
            policy: ConfiguredPermissionPolicy {
                decision_lookup: Arc::new(move |name| permissions.get_decision(name)),
                confirmation_policy: confirmation,
            },
        }
    }
}
impl PermissionPolicy for ConfigPermissionPolicy {
    fn decide(&self, request: PermissionRequest) -> BoxFuture<'_, PermissionDecision> {
        self.policy.decide(request)
    }
}
