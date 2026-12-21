use super::{
    catalog::RegistryToolCatalog,
    runtime::{
        arg_validation::validate_and_normalize,
        catalog::{Prepared, RegisteredTool, ToolHandler, ToolRegistry},
    },
};
use crate::{
    application::{
        sandbox::SandboxSettings,
        workspace_context::{
            sandbox_roots, use_sandbox, use_sandbox_async, use_working_dir, use_working_dir_async,
        },
    },
    core::{
        model_mapper::truthy,
        models::{
            agent::AgentMode,
            agent_events::{ActivityChanged, RoundProgressEvent, ToolFinished, ToolStarted},
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
        },
        ports::{
            cancellation::{CancellationSource, CancellationSourceFactory},
            diagnostics::DiagnosticSink,
            events::EventSink,
            hooks::HookPort,
            permission::PermissionPolicy,
            tools::ToolExecutor,
        },
    },
};
use futures::future::BoxFuture;
use serde_json::{json, Value};
use std::{
    path::{Path, PathBuf},
    sync::Arc,
    time::Instant,
};

pub type BindCancellation = Arc<dyn Fn(Option<Arc<dyn CancellationSource>>) + Send + Sync>;
pub type PrepareResult = Arc<dyn Fn(&mut ToolResult) + Send + Sync>;

/// Own the per-tool working directory and sandbox context during dispatch.
pub trait HandlerContext: Send + Sync {
    fn dispatch(
        &self,
        handler: ToolHandler,
        call: ToolCall,
        directory: PathBuf,
        cancellation: Arc<dyn CancellationSource>,
        prepared: Option<Prepared>,
    ) -> BoxFuture<'static, Result<ToolResult, String>>;
}

pub struct WorkingDirectoryContext;

impl HandlerContext for WorkingDirectoryContext {
    fn dispatch(
        &self,
        handler: ToolHandler,
        call: ToolCall,
        directory: PathBuf,
        _cancellation: Arc<dyn CancellationSource>,
        prepared: Option<Prepared>,
    ) -> BoxFuture<'static, Result<ToolResult, String>> {
        let roots = sandbox_roots();
        Box::pin(async move {
            match handler {
                ToolHandler::Sync(handler) => tokio::task::spawn_blocking(move || {
                    use_sandbox(roots, || {
                        use_working_dir(directory, || handler(&call, prepared.as_ref()))
                    })
                })
                .await
                .map_err(|e| e.to_string())?,
                ToolHandler::Async(handler) => {
                    use_sandbox_async(
                        roots,
                        use_working_dir_async(
                            directory,
                            async move { handler(call, prepared).await },
                        ),
                    )
                    .await
                }
            }
        })
    }
}

/// Execute concrete tools using run-owned state and lifecycle policy.
pub struct RegistryToolExecutor {
    pub registry: Arc<ToolRegistry>,
    pub catalog: Arc<RegistryToolCatalog>,
    pub permission_policy: Option<Arc<dyn PermissionPolicy>>,
    pub event_sink: Arc<dyn EventSink>,
    pub hooks: Arc<dyn HookPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub cancellation_factory: Arc<dyn CancellationSourceFactory>,
    pub mode: AgentMode,
    pub handler_context: Arc<dyn HandlerContext>,
    pub bind_cancellation: BindCancellation,
    pub prepare_result: Option<PrepareResult>,
    pub sandbox_workspace: Option<PathBuf>,
}

struct CancellationGuard<'a> {
    cancellation: Arc<dyn CancellationSource>,
    executor: &'a RegistryToolExecutor,
    activity: bool,
    finished: bool,
}
impl Drop for CancellationGuard<'_> {
    fn drop(&mut self) {
        if !self.finished {
            self.cancellation.cancel();
        }
        (self.executor.bind_cancellation)(None);
        if self.activity {
            self.executor.event_sink.emit(
                &ActivityChanged {
                    activity: "idle".into(),
                }
                .into(),
            );
        }
    }
}

fn object(value: Value) -> JsonMap {
    let Value::Object(object) = value else {
        unreachable!("tool event must be an object")
    };
    object
}
fn error_result(call: &ToolCall, output: impl Into<String>, exit_code: i64) -> ToolResult {
    ToolResult {
        name: call.tool_name.clone(),
        status: "error".into(),
        output: output.into(),
        exit_code,
        command: call.command.clone(),
        source_call_id: call.id.clone(),
        ..Default::default()
    }
}

impl RegistryToolExecutor {
    fn prepared_result(&self, result: &mut ToolResult) {
        if let Some(prep) = &self.prepare_result {
            prep(result);
        }
    }

    fn finished_event(&self, call: &ToolCall, result: &ToolResult, elapsed_seconds: f64) {
        self.event_sink.emit(
            &ToolFinished {
                call: call.clone(),
                result: result.clone(),
                elapsed_seconds,
                ..Default::default()
            }
            .into(),
        );
    }
    fn started_event(&self, call: &ToolCall) {
        self.event_sink.emit(
            &ToolStarted {
                call: call.clone(),
                ..Default::default()
            }
            .into(),
        );
    }

    fn sandbox_error(&self, call: &ToolCall, error: impl Into<String>) -> ToolResult {
        let mut result = error_result(call, error, 1);
        self.prepared_result(&mut result);
        if self
            .registry
            .get_shared(&call.tool_name)
            .is_some_and(|t| t.descriptor.category != "control")
        {
            self.finished_event(call, &result, 0.0);
        }
        result
    }

    async fn dispatch(
        &self,
        tool: &RegisteredTool,
        call: ToolCall,
        dir: &Path,
        cancellation: Arc<dyn CancellationSource>,
        prepared: Option<Prepared>,
    ) -> Result<ToolResult, String> {
        self.handler_context
            .dispatch(
                tool.handler.clone(),
                call,
                dir.to_owned(),
                cancellation,
                prepared,
            )
            .await
    }

    pub async fn execute(&self, call: ToolCall, working_directory: &Path) -> ToolResult {
        self.try_execute(call.clone(), working_directory)
            .await
            .unwrap_or_else(|error| error_result(&call, error, 1))
    }

    pub async fn try_execute(
        &self,
        call: ToolCall,
        working_directory: &Path,
    ) -> Result<ToolResult, String> {
        let workspace = self
            .sandbox_workspace
            .as_deref()
            .unwrap_or(working_directory);
        let roots = match SandboxSettings::load(self.catalog.settings.as_ref())
            .and_then(|s| s.roots(workspace))
        {
            Ok(roots) => roots,
            Err(error) => return Ok(self.sandbox_error(&call, format!("[sandbox] {error}"))),
        };
        use_sandbox_async(roots, self.execute_scoped(call, working_directory)).await
    }

    async fn execute_scoped(
        &self,
        mut call: ToolCall,
        working_directory: &Path,
    ) -> Result<ToolResult, String> {
        let Some(tool) = self
            .registry
            .get_shared(&call.tool_name)
            .filter(|tool| self.catalog.is_visible(tool, self.mode))
        else {
            let available = self.catalog.available_names(self.mode, None).join(", ");
            return Ok(error_result(
                &call,
                format!(
                    "Unknown tool '{}'. Available tools: {available}",
                    call.tool_name
                ),
                1,
            ));
        };
        if !self.catalog.is_enabled(&call.tool_name) {
            return Ok(error_result(
                &call,
                format!("Tool '{}' is disabled", call.tool_name),
                1,
            ));
        }
        let restricted = sandbox_roots().is_some();
        if restricted && tool.requires_unrestricted_filesystem {
            return Ok(self.sandbox_error(
                &call,
                format!(
                    "[sandbox] Tool '{}' requires access to all folders",
                    call.tool_name
                ),
            ));
        }
        let Some(descriptor) = self.catalog.available_descriptor(&tool, self.mode) else {
            let available = self
                .catalog
                .available_names(self.mode, Some(&call.tool_name))
                .join(", ");
            return Ok(error_result(
                &call,
                format!(
                    "Tool '{}' is not available in {} mode. Available tools: {available}",
                    call.tool_name,
                    self.mode.value()
                ),
                1,
            ));
        };
        let activity = descriptor.category != "control";
        let (normalized, error) =
            validate_and_normalize(&call.tool_name, &call.args, Some(&descriptor));
        if let Some(error) = error {
            let mut result = error_result(&call, error, 1);
            self.prepared_result(&mut result);
            if activity {
                self.finished_event(&call, &result, 0.0);
            }
            return Ok(result);
        }
        call.args = normalized;
        let prepared = match tool
            .prepare
            .as_ref()
            .map(|prep| prep(&call, working_directory))
            .transpose()
        {
            Ok(prepared) => prepared,
            Err(error) => {
                let mut result = error_result(&call, error, 1);
                self.prepared_result(&mut result);
                self.finished_event(&call, &result, 0.0);
                return Ok(result);
            }
        };
        if tool.permission_required {
            let mut request =
                use_working_dir(working_directory, || (tool.permission_assessor)(&call));
            // The approved workflow identity describes the immutable bytes
            // that will be staged, not whatever is at the path after approval.
            if let Some(snapshot) = prepared.as_ref().and_then(|value| {
                value.downcast_ref::<super::super::persistence::workflows::WorkflowSource>()
            }) {
                request
                    .risk
                    .facts
                    .push(format!("Snapshot SHA-256: {}", snapshot.sha256()));
            }
            let (allowed, reason) = if let Some(policy) = &self.permission_policy {
                let decision =
                    use_working_dir_async(working_directory, policy.try_decide(request)).await?;
                (decision.allowed, decision.reason)
            } else {
                (false, "Tool execution denied".into())
            };
            if !allowed {
                let reason = if reason.is_empty() {
                    "Tool execution denied"
                } else {
                    &reason
                };
                let mut result = error_result(&call, format!("[permission denied] {reason}"), 1);
                self.prepared_result(&mut result);
                self.started_event(&call);
                self.finished_event(&call, &result, 0.0);
                self.diagnostics.transcript(
                    "tool",
                    &result.output,
                    &object(json!({
                        "tool":call.tool_name,"call_id":call.id,"permission_denied":true,
                    })),
                );
                return Ok(result);
            }
        }
        if !restricted {
            let outcome = self.hooks.run(
                "PreToolUse",
                object(json!({"tool_name":call.tool_name,"tool_input":call.args})),
                working_directory,
            );
            if outcome.get("blocked").is_some_and(truthy) {
                let reason = outcome
                    .get("block_reason")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or("Blocked by PreToolUse hook");
                return Ok(error_result(&call, reason, 2));
            }
        }

        let cancellation = self.cancellation_factory.call();
        let values =
            object(json!({"tool":call.tool_name,"category":descriptor.category,"call_id":call.id}));
        let start = Instant::now();
        (self.bind_cancellation)(Some(cancellation.clone()));
        let mut guard = CancellationGuard {
            executor: self,
            cancellation: cancellation.clone(),
            activity,
            finished: false,
        };

        if activity {
            self.started_event(&call);
            self.event_sink.emit(
                &RoundProgressEvent {
                    kind: "call_started".into(),
                    call: call.tool_name.clone(),
                    ..Default::default()
                }
                .into(),
            );
            self.event_sink.emit(
                &ActivityChanged {
                    activity: "tool".into(),
                }
                .into(),
            );
        }
        self.diagnostics.record(
            "debug",
            "tool.execution.started",
            "Tool execution started",
            &values,
        );
        let mut result = match self
            .dispatch(
                &tool,
                call.clone(),
                working_directory,
                cancellation,
                prepared,
            )
            .await
        {
            Ok(result) => result,
            Err(error) if error.starts_with("[sandbox]") => error_result(&call, error, 1),
            Err(error) => {
                let reported = if error.contains("Error: ") {
                    error
                } else {
                    format!("RuntimeError: {error}")
                };
                self.diagnostics.record(
                    "warning",
                    "tool.error",
                    &format!("Tool {} raised {reported}", call.tool_name),
                    &values,
                );
                error_result(&call, format!("Internal tool error: {reported}"), 1)
            }
        };
        if result.elapsed == 0.0 {
            result.elapsed = start.elapsed().as_secs_f64();
        }
        result.source_call_id = call.id.clone();
        if !restricted {
            let payload = object(json!({"tool_name":call.tool_name,"tool_input":call.args,
                "tool_response":{"status":result.status,"exit_code":result.exit_code}}));
            let outcome = self.hooks.run("PostToolUse", payload, working_directory);
            if let Some(context) = outcome
                .get("context_text")
                .and_then(Value::as_str)
                .filter(|ctx| !ctx.is_empty())
            {
                if !result.output.is_empty() {
                    result.output.push_str("\n\n");
                }
                result.output.push_str("[hook] ");
                result.output.push_str(context);
            }
        }
        let mut finished = values.clone();
        finished.extend(object(json!({"status":result.status,"exit_code":result.exit_code,"elapsed_seconds":result.elapsed})));
        self.diagnostics.record(
            "debug",
            "tool.execution.finished",
            "Tool execution finished",
            &finished,
        );
        let mut transcript = values;
        transcript.insert("args".into(), Value::Object(call.args.clone()));
        self.diagnostics
            .transcript("tool", &result.output, &transcript);
        self.prepared_result(&mut result);
        if activity {
            self.finished_event(&call, &result, result.elapsed);
            self.event_sink.emit(
                &RoundProgressEvent {
                    kind: "call_finished".into(),
                    call: call.tool_name,
                    outcome: Some(result.status.clone()),
                    ..Default::default()
                }
                .into(),
            );
        }
        guard.finished = true;
        Ok(result)
    }
}

impl ToolExecutor for RegistryToolExecutor {
    fn execute<'a>(
        &'a self,
        call: ToolCall,
        working_directory: &'a Path,
    ) -> BoxFuture<'a, ToolResult> {
        Box::pin(RegistryToolExecutor::execute(self, call, working_directory))
    }

    fn try_execute<'a>(
        &'a self,
        call: ToolCall,
        working_directory: &'a Path,
    ) -> BoxFuture<'a, Result<ToolResult, String>> {
        Box::pin(RegistryToolExecutor::try_execute(
            self,
            call,
            working_directory,
        ))
    }
}
