use super::{runner::run_hooks_until, schema::HookOutcome};
use crate::core::{models::primitives::JsonMap, ports::hooks::HookPort};
use serde_json::json;
use std::{path::Path, sync::Arc};
#[derive(Clone, Default)]
pub struct RuntimeHooks {
    pub cancelled: Option<Arc<dyn Fn() -> bool + Send + Sync>>,
}
impl RuntimeHooks {
    pub fn run_with(
        &self,
        event: &str,
        payload: JsonMap,
        working_directory: &Path,
        execute: impl FnOnce(&str, Option<&JsonMap>, Option<&Path>) -> HookOutcome,
    ) -> JsonMap {
        let outcome = execute(event, Some(&payload), Some(working_directory));
        json!({"blocked":outcome.blocked,"block_reason":outcome.block_reason,"stop":outcome.stop,
            "system_messages":outcome.system_messages,"additional_context":outcome.additional_context,"context_text":outcome.context_text()}).as_object().unwrap().clone()
    }
}
impl HookPort for RuntimeHooks {
    fn run(&self, event: &str, payload: JsonMap, working_directory: &Path) -> JsonMap {
        self.run_with(event, payload, working_directory, |event, payload, dir| {
            run_hooks_until(event, payload, dir, self.cancelled.as_deref())
        })
    }
}
