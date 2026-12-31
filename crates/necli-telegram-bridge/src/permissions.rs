use super::{event_mirror::tr, view_helpers::escape_html};
use crate::{
    core::{
        models::permission::{PermissionDecision, PermissionRequest},
        ports::permission::PermissionPolicy,
    },
    interfaces::shared::localization::Localization,
};
use futures::future::BoxFuture;
use serde_json::json;
use std::sync::Arc;
pub trait ApprovalBridge: Send + Sync {
    fn is_running(&self) -> bool;
    fn localization(&self) -> Localization<'_>;
    fn request_approval<'a>(&'a self, text: &'a str) -> BoxFuture<'a, Option<bool>>;
}
pub struct TelegramPermissionBroker {
    bridge: Arc<dyn ApprovalBridge>,
}
impl TelegramPermissionBroker {
    pub fn new(bridge: Arc<dyn ApprovalBridge>) -> Self {
        Self { bridge }
    }
}
impl PermissionPolicy for TelegramPermissionBroker {
    fn decide(&self, request: PermissionRequest) -> BoxFuture<'_, PermissionDecision> {
        Box::pin(async move {
            let unavailable = PermissionDecision {
                allowed: false,
                reason: "Telegram approval is unavailable".into(),
            };
            if !self.bridge.is_running() {
                return unavailable;
            }
            let resources = request.resources.join(", ");
            let mut description = tr(
                Some(&self.bridge.localization()),
                "tgm.permission_request",
                json!({"operation":request.operation,"resources":resources,"risk":request.risk.level}),
            );
            if !request.risk.facts.is_empty() {
                description.push('\n');
                description.push_str(&request.risk.facts.join("\n"))
            }
            let Some(answer) = self
                .bridge
                .request_approval(&escape_html(description))
                .await
            else {
                return unavailable;
            };
            PermissionDecision {
                allowed: answer,
                reason: "telegram approval".into(),
            }
        })
    }
}
