use crate::core::{
    model_mapper::{value_text, truthy},
    models::{
        permission::PermissionRequest,
        tools::{ToolCall, ToolDescriptor, ToolResult},
    },
    ports::{
        diagnostics::DiagnosticSink, hooks::HookPort, permission::PermissionPolicy,
        tools::ToolExecutor,
    },
};
use futures::FutureExt;
use serde_json::json;
use std::{panic::AssertUnwindSafe, path::Path, sync::Arc, time::Instant};

pub(crate) fn append_hook_context(result: &mut ToolResult, context: &str) {
    for output in std::iter::once(&mut result.output).chain(result.model_output.iter_mut()) {
        if !output.is_empty() {
            output.push_str("\n\n");
        }
        output.push_str("[hook] ");
        output.push_str(context);
    }
}

#[derive(Clone)]
pub struct ToolExecutionService {
    pub executor: Arc<dyn ToolExecutor>,
    pub hooks: Arc<dyn HookPort>,
    pub permission_policy: Arc<dyn PermissionPolicy>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
}

impl ToolExecutionService {
    pub async fn execute(
        &self,
        call: ToolCall,
        descriptor: &ToolDescriptor,
        permission_request: PermissionRequest,
        working_directory: &Path,
    ) -> ToolResult {
        let decision = self.permission_policy.decide(permission_request).await;
        let failure = |output, exit_code| ToolResult {
            name: call.tool_name.clone(),
            status: "error".into(),
            output,
            exit_code,
            command: call.command.clone(),
            source_call_id: call.id.clone(),
            ..Default::default()
        };
        if !decision.allowed {
            let reason = if decision.reason.is_empty() {
                "Tool execution denied".into()
            } else {
                decision.reason
            };
            return failure(reason, 1);
        }
        let mut payload = json!({"tool_name":call.tool_name,"tool_input":call.args})
            .as_object()
            .unwrap()
            .clone();
        let outcome = self
            .hooks
            .run("PreToolUse", payload.clone(), working_directory);
        if outcome.get("blocked").is_some_and(truthy) {
            let reason = outcome
                .get("block_reason")
                .filter(|v| truthy(v))
                .map(value_text)
                .unwrap_or_else(|| "Blocked by PreToolUse hook".into());
            return failure(reason, 2);
        }
        let mut values =
            json!({"tool":call.tool_name, "category":descriptor.category, "call_id":call.id})
                .as_object()
                .unwrap()
                .clone();
        let started = Instant::now();
        self.diagnostics.record(
            "debug",
            "tool.execution.started",
            "Tool execution started",
            &values,
        );
        let mut result = match AssertUnwindSafe(async {
            self.executor
                .try_execute(call.clone(), working_directory)
                .await
        })
        .catch_unwind()
        .await
        {
            Ok(Ok(result)) => result,
            Ok(Err(error)) => {
                self.diagnostics.record(
                    "warning",
                    "tool.error",
                    &format!("Tool {} raised {error}", call.tool_name),
                    &values,
                );
                failure(format!("Internal tool error: {error}"), 1)
            }
            Err(error) => {
                let message = error
                    .downcast_ref::<String>()
                    .map(String::as_str)
                    .or_else(|| error.downcast_ref::<&str>().copied())
                    .unwrap_or("unknown panic");
                self.diagnostics.record(
                    "warning",
                    "tool.error",
                    &format!("Tool {} raised Panic: {message}", call.tool_name),
                    &values,
                );
                failure(format!("Internal tool error: Panic: {message}"), 1)
            }
        };
        if result.elapsed == 0.0 {
            result.elapsed = started.elapsed().as_secs_f64();
        }
        result.source_call_id = call.id;
        payload.insert(
            "tool_response".into(),
            json!({"status":result.status,"exit_code":result.exit_code}),
        );
        let outcome = self.hooks.run("PostToolUse", payload, working_directory);
        if let Some(context) = outcome.get("context_text").filter(|v| truthy(v)) {
            append_hook_context(&mut result, &value_text(context));
        }
        let mut end_values = values.clone();
        end_values.insert("status".into(), result.status.clone().into());
        end_values.insert("exit_code".into(), result.exit_code.into());
        end_values.insert("elapsed_seconds".into(), result.elapsed.into());
        self.diagnostics.record(
            "debug",
            "tool.execution.finished",
            "Tool execution finished",
            &end_values,
        );
        values.insert("args".into(), call.args.into());
        self.diagnostics.transcript("tool", &result.output, &values);
        result
    }
}
