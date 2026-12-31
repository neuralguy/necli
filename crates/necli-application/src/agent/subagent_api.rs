use super::{
    loop_kernel::{
        ConversationPort, LoopError, LoopPolicy, LoopResponse, LoopResult, LoopStop,
        ModelRequestPort, ModelToolLoop, RunBudget, RunProfile, ToolCatalogView, ToolExecutionPort,
    },
    sanitizer::sanitize_response,
    subagents::{
        changes::TaskChanges,
        contracts::FinalAnswerGuard,
        format::expand_scout_ranges,
        integration_review::assess_verification,
        roles::{role_has_tool, verification_check_tool},
        scheduler::{subagent_budgets, SubagentScheduler, TaskWave, MIN_SUBAGENT_NETWORK_TIMEOUT},
        store::SubagentStore,
        structured_output::{response_validator, StructuredOutputGuard},
    },
};
use crate::{
    application::{
        context_pruner::{prune_messages, PruneOptions},
        model_request_scope::model_request_scope,
        model_routes::ModelRouteResolver,
        presets::service::AgentPresetService,
        prompts::{
            assembler::PromptContextAssembler, builder::PromptBuilder,
            runtime_events::runtime_user_message,
        },
        providers::service::ProviderService,
        splitlines,
        tools::model_schemas::model_tool_schema,
        workspace_context::resolve_non_strict,
    },
    core::{
        model_mapper::{content_to_text, string_repr, truthy},
        models::{
            agent::{AgentMode, ModelSelection},
            agent_events::SubagentProgressEvent,
            primitives::JsonMap,
            provider_messages::{AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage},
            subagents::{SubagentResult, SubagentTask},
            tools::{ToolCall, ToolDescriptor, ToolResult},
            workspace::{AgentPreset, WorkspaceLease},
        },
        ports::{
            background::FinishEvent,
            cancellation::SubagentControlPort,
            diagnostics::DiagnosticSink,
            events::EventSink,
            model_access::ModelAccess,
            tools::{ToolCatalog, ToolExecutor},
            workspace::WorkspaceProvisioner,
        },
    },
};
use futures::future::{AbortHandle, Abortable, BoxFuture};
use parking_lot::Mutex;
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, HashMap, HashSet, VecDeque},
    ops::Deref,
    path::{Path, PathBuf},
    sync::{Arc, LazyLock},
    time::Instant,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct _TextToolCallError(pub String);
impl std::fmt::Display for _TextToolCallError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for _TextToolCallError {}
pub fn _reject_text_tool_calls(text: &str) -> Result<(), _TextToolCallError> {
    let mut content = text.trim_start();
    if content.starts_with("\x60\x60\x60") {
        content = content.split_once('\n').map_or("", |(_, s)| s.trim_start())
    }
    if content
        .strip_prefix('{')
        .is_some_and(|s| s.trim_start().starts_with("\"tool_uses\""))
    {
        return Err(_TextToolCallError(
            "Tool calls must use native function calls, not a textual tool_uses envelope".into(),
        ));
    }
    for line in splitlines(content) {
        let Some((opening, _)) = line
            .trim_start()
            .strip_prefix('<')
            .and_then(|s| s.split_once('>'))
        else {
            continue;
        };
        let Some(tag) = opening.split_whitespace().next() else {
            continue;
        };
        let tag = tag.strip_prefix('/').unwrap_or(tag);
        let tag = tag.strip_prefix("antml:").unwrap_or(tag);
        if matches!(
            tag,
            "tool_call"
                | "tool_calls"
                | "arg_key"
                | "arg_value"
                | "function_calls"
                | "invoke"
                | "parameter"
        ) {
            return Err(_TextToolCallError(
                "Tool calls must use native function calls, not textual XML tool-call markup"
                    .into(),
            ));
        }
    }
    Ok(())
}
pub fn _is_git_shell_command(command: &str) -> bool {
    static GIT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)(?:^|[^\p{L}\p{N}_])git(?:$|[^\p{L}\p{N}_])").unwrap());
    GIT.is_match(command)
}
pub fn _safe_merge_git_command(command: &str, read_only: bool) -> bool {
    if command.contains(['\n', '\r', ';', '&', '|', '\x60', '$', '>', '<', '(', ')']) {
        return false;
    }
    let Some(parts) = shlex::split(command) else {
        return false;
    };
    if parts.len() < 2 || parts[0] != "git" {
        return false;
    }
    let op = parts[1].as_str();
    let arguments = &parts[2..];
    if read_only && matches!(op, "merge" | "commit" | "add") {
        return false;
    }
    if op == "merge" {
        return arguments.len() == 3
            && arguments[..2] == ["--no-ff", "--no-edit"]
            && arguments[2].starts_with("subagent/")
            && !arguments[2].contains("..")
            && !arguments[2].contains(['~', '^', ':', '\\', '*', '?', '[']);
    }
    if op == "commit" {
        return arguments == ["--no-edit"]
            || (arguments.len() == 2 && arguments[0] == "-m" && !arguments[1].trim().is_empty());
    }
    let allowed: &[&str] = match op {
        "status" => &[
            "--short",
            "-s",
            "--porcelain",
            "--porcelain=v1",
            "--porcelain=v2",
            "--branch",
            "-b",
        ],
        "diff" => &[
            "--stat",
            "--name-only",
            "--name-status",
            "--cached",
            "--staged",
            "--check",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--diff-filter=U",
            "-U0",
        ],
        "add" => &["-A", "--all", "-u", "--update"],
        "log" => &["--oneline", "--graph", "--decorate", "--all", "--no-color"],
        "show" => &[
            "--stat",
            "--name-only",
            "--name-status",
            "--oneline",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
        ],
        "rev-parse" => &["--verify", "--short", "--quiet", "-q"],
        "merge-base" => &["--is-ancestor", "--all"],
        "ls-files" => &[
            "--unmerged",
            "-u",
            "--stage",
            "-s",
            "--cached",
            "--modified",
            "--deleted",
        ],
        _ => return false,
    };
    let mut paths_only = false;
    for argument in arguments {
        if argument == "--" && !paths_only {
            paths_only = true;
            continue;
        }
        if argument.starts_with('-') && !paths_only {
            if !allowed.contains(&argument.as_str()) {
                return false;
            }
            continue;
        }
        if op == "status" && !paths_only {
            return false;
        }
        if op == "add" || paths_only {
            let path = Path::new(argument);
            if path.is_absolute() || path.iter().any(|c| c == ".." || c == ".git") {
                return false;
            }
        }
    }
    true
}

pub fn resolve_subagent_model(
    requested: Option<&str>,
    requested_provider: Option<&str>,
    default_provider_id: &str,
    default_model_id: &str,
    routes: &ModelRouteResolver,
    providers: &ProviderService,
) -> (String, String) {
    let Some(query) = requested.map(str::trim).filter(|s| !s.is_empty()) else {
        let r = routes.effective_route("helper", default_provider_id, default_model_id);
        return (r.provider_id, r.model_id);
    };
    let lower = query.to_lowercase();
    let requested_provider = requested_provider.filter(|s| !s.is_empty());
    let provider = requested_provider.unwrap_or(default_provider_id).trim();
    if let Some(home) = providers.get_provider(provider).filter(|p| p.enabled) {
        for model in &home.models {
            if model.model_id.to_lowercase() == lower || model.display_name.to_lowercase() == lower
            {
                return (provider.into(), model.model_id.clone());
            }
        }
        let mut matches = home.models.iter().filter(|m| {
            m.model_id.to_lowercase().contains(&lower)
                || m.display_name.to_lowercase().contains(&lower)
        });
        if let (Some(model), None) = (matches.next(), matches.next()) {
            return (provider.into(), model.model_id.clone());
        }
    }
    if requested_provider.is_some() {
        return (provider.into(), query.into());
    }
    providers
        .resolve_model(query)
        .unwrap_or_else(|| (default_provider_id.into(), query.into()))
}
#[allow(clippy::too_many_arguments)]
pub fn resolve_subagent_task_model(
    requested_model: Option<&str>,
    requested_provider: Option<&str>,
    preset_model: Option<&str>,
    role: Option<&str>,
    model_route: Option<&str>,
    default_provider_id: &str,
    default_model_id: &str,
    routes: &ModelRouteResolver,
    providers: &ProviderService,
    preset_provider: Option<&str>,
) -> (String, String) {
    let explicit = requested_model.filter(|s| !s.is_empty() && *s != "default");
    let mut provider = requested_provider.filter(|s| !s.is_empty() && *s != "default");
    let preset_provider = preset_provider.filter(|s| !s.is_empty());
    let main = || (default_provider_id.to_owned(), default_model_id.to_owned());
    if explicit.is_none() && preset_model == Some("main") {
        return main();
    }
    if let Some(requested) = explicit.or(preset_model).filter(|s| !s.is_empty()) {
        if explicit.is_none() && preset_provider.is_none() && provider.is_none() {
            let helper = routes.effective_route("helper", default_provider_id, default_model_id);
            if requested.trim().to_lowercase() == helper.model_id.to_lowercase() {
                return (helper.provider_id, helper.model_id);
            }
        }
        if explicit.is_none() && provider.is_none() {
            provider = preset_provider
        }
        return resolve_subagent_model(
            Some(requested),
            provider,
            default_provider_id,
            default_model_id,
            routes,
            providers,
        );
    }
    if model_route == Some("main") || !matches!(role, Some("scout" | "implement" | "verify")) {
        return main();
    }
    resolve_subagent_model(
        None,
        None,
        default_provider_id,
        default_model_id,
        routes,
        providers,
    )
}

pub struct SystemExtensionOptions<'a> {
    pub preset_name: &'a str,
    pub preset_body: &'a str,
    pub dependency_context: &'a str,
    pub brief: &'a str,
    pub goal_items: &'a [(String, String)],
    pub role: &'a str,
    pub foreground_timeout_seconds: f64,
    pub code: bool,
    pub schema: Option<&'a Value>,
}
pub type SystemExtension =
    Arc<dyn for<'a> Fn(SystemExtensionOptions<'a>) -> Result<Vec<String>, String> + Send + Sync>;
pub type PromptAssemblerFactory = Arc<dyn Fn() -> PromptContextAssembler + Send + Sync>;
pub type ExecutorFactory = Arc<
    dyn Fn(Arc<dyn SubagentControlPort>, &str, Option<&AgentPreset>) -> Arc<dyn ToolExecutor>
        + Send
        + Sync,
>;
pub type WorkerResponse = (String, i64, Option<String>);
#[derive(Clone)]
pub struct SubagentDependencies {
    pub provisioner: Arc<dyn WorkspaceProvisioner>,
    pub preset_service: Arc<AgentPresetService>,
    pub scheduler: Arc<SubagentScheduler>,
    pub model_access: Arc<dyn ModelAccess>,
    pub routes: Arc<ModelRouteResolver>,
    pub providers: Arc<ProviderService>,
    pub prompt_assembler_factory: PromptAssemblerFactory,
    pub prompt_builder: Arc<PromptBuilder>,
    pub build_system_extension: SystemExtension,
    pub catalog: Arc<dyn ToolCatalog>,
    pub executor_factory: ExecutorFactory,
    pub foreground_timeout_seconds: f64,
    pub diagnostics: Arc<dyn DiagnosticSink>,
}

#[derive(Clone)]
pub struct WorkerOptions {
    pub index: i64,
    pub prompt: String,
    pub provider_id: String,
    pub model_id: String,
    pub proof: String,
    pub event_sink: Arc<dyn EventSink>,
    pub run_id: String,
    pub control: Arc<dyn SubagentControlPort>,
    pub lease: Option<WorkspaceLease>,
    pub role: String,
    pub project_root: String,
    pub model_access: Arc<dyn ModelAccess>,
    pub prompt_assembler: PromptContextAssembler,
    pub prompt_builder: Arc<PromptBuilder>,
    pub build_system_extension: SystemExtension,
    pub catalog: Arc<dyn ToolCatalog>,
    pub executor: Arc<dyn ToolExecutor>,
    pub store: Arc<dyn SubagentStore>,
    pub foreground_timeout_seconds: f64,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub dep_context: String,
    pub brief: String,
    pub goal_items: Vec<(String, String)>,
    pub preset: Option<AgentPreset>,
    pub allowed_verify_cwds: Vec<String>,
    pub max_context_tokens: i64,
    pub max_wall_sec: f64,
    pub effort: String,
    pub code: bool,
    pub first_response: Option<Arc<FinishEvent>>,
    pub schema: Option<Value>,
}
pub struct WorkerState {
    pub output: Value,
    pub iterations: i64,
    pub _last_input_tokens: i64,
    pub _spent_tokens: i64,
    pub _active_iteration: i64,
    pub activity_start_time: Instant,
    pub messages: Vec<BaseMessage>,
    pub changes: TaskChanges,
    pub files_changed: BTreeSet<String>,
    pub observed_checks: i64,
    pub _scout_calls: Vec<(String, JsonMap)>,
    pub _scout_tool_calls: i64,
    pub _scout_next_reminder_at: i64,
    pub _usage_sequence: i64,
    pub emit_terminal_event: bool,
}
pub struct _ApiSubagentRunner {
    pub options: WorkerOptions,
    pub working_dir: String,
    pub allowed_verify_cwds: HashSet<PathBuf>,
    pub state: Arc<Mutex<WorkerState>>,
}
impl Deref for _ApiSubagentRunner {
    type Target = WorkerOptions;
    fn deref(&self) -> &Self::Target {
        &self.options
    }
}
fn error_text(kind: &str, error: impl ToString) -> String {
    let s = error.to_string();
    if s.split_once(": ")
        .is_some_and(|(k, _)| k.ends_with("Error") || k.ends_with("Exception"))
    {
        s
    } else {
        format!("{kind}: {s}")
    }
}
impl _ApiSubagentRunner {
    pub fn new(mut options: WorkerOptions) -> Result<Arc<Self>, String> {
        let working_dir = options
            .lease
            .as_ref()
            .map(|lease| lease.path.to_string_lossy().into_owned())
            .unwrap_or_else(|| options.project_root.clone());
        if let Some(preset) = options
            .preset
            .as_ref()
            .filter(|_| options.effort == "default")
        {
            options.effort = preset.effort.clone()
        }
        let allowed_verify_cwds = options
            .allowed_verify_cwds
            .iter()
            .map(|folder| resolve_non_strict(Path::new(folder)))
            .collect::<Result<_, _>>()
            .map_err(|e| e.to_string())?;
        let changes = TaskChanges::new(Path::new(&working_dir)).map_err(|e| e.to_string())?;
        let state = Mutex::new(WorkerState {
            output: Value::Null,
            iterations: 0,
            _last_input_tokens: 0,
            _spent_tokens: 0,
            _active_iteration: 0,
            activity_start_time: Instant::now(),
            messages: vec![],
            changes,
            files_changed: BTreeSet::new(),
            observed_checks: 0,
            _scout_calls: vec![],
            _scout_tool_calls: 0,
            _scout_next_reminder_at: 30,
            _usage_sequence: 0,
            emit_terminal_event: true,
        });
        Ok(Arc::new(Self {
            options,
            working_dir,
            allowed_verify_cwds,
            state: Arc::new(state),
        }))
    }
    pub fn _system_prompt_blocks(&self) -> Result<Vec<String>, String> {
        let context = self.prompt_assembler.assemble_subagent(&self.working_dir);
        let preset_name = self.preset.as_ref().map_or("", |p| p.name.as_str());
        let preset_body = self
            .preset
            .as_ref()
            .filter(|p| !p.system)
            .map_or("", |p| p.body.as_str());
        let mut extension = (self.build_system_extension)(SystemExtensionOptions {
            preset_name,
            preset_body,
            dependency_context: &self.dep_context,
            brief: &self.brief,
            goal_items: &self.goal_items,
            role: &self.role,
            foreground_timeout_seconds: self.foreground_timeout_seconds,
            code: self.code,
            schema: self.schema.as_ref(),
        })?;
        let prompt = self.prompt_builder.build(&context);
        let (environment, workspace) = prompt.rsplit_once('\n').unwrap_or(("", &prompt));
        extension.push(environment.into());
        extension.push(workspace.into());
        Ok(extension)
    }
    pub fn _build_system_prompt(&self) -> Result<String, String> {
        Ok(self._system_prompt_blocks()?.join("\n\n"))
    }
    pub fn _tools_schema(&self) -> Vec<JsonMap> {
        let mut schemas = Vec::new();
        for descriptor in self.catalog.descriptors(AgentMode::PLANNING) {
            if !role_has_tool(&self.role, &descriptor.name, self.preset.as_ref()) {
                continue;
            }
            let mut schema = model_tool_schema(&descriptor);
            let parameters = &mut schema["function"]["parameters"];
            if self.role == "verify"
                && descriptor.category == "process"
                && !self.allowed_verify_cwds.is_empty()
            {
                parameters["properties"]["cwd"] = json!({"type":"string","description":"Absolute path to an authorized dependency worktree"});
            }
            if descriptor.policy.background_capable {
                if let Some(props) = parameters
                    .get_mut("properties")
                    .and_then(Value::as_object_mut)
                {
                    props.shift_remove("background");
                }
                if let Some(required) = parameters.get_mut("required").and_then(Value::as_array_mut)
                {
                    if let Some(i) = required.iter().position(|v| v == "background") {
                        required.remove(i);
                    }
                }
            }
            schemas.push(schema);
        }
        schemas
    }
    pub fn _pruned_messages(&self) -> Result<Vec<BaseMessage>, String> {
        let mut state = self.state.lock();
        let (messages, _) = prune_messages(
            &state.messages,
            PruneOptions::default(),
            self.diagnostics.as_ref(),
        )?;
        state.messages = messages.clone();
        Ok(messages)
    }
    pub fn spent_tokens(&self) -> i64 {
        self.state.lock()._spent_tokens
    }
    pub fn progress(&self, kind: &str) -> SubagentProgressEvent {
        SubagentProgressEvent {
            run_id: self.run_id.clone(),
            index: self.index,
            kind: kind.into(),
            model_label: self.model_id.clone(),
            ..Default::default()
        }
    }
    pub fn _track_usage(&self, usage: &JsonMap, text: &str) {
        let iteration = self.state.lock()._usage_sequence;
        self.event_sink.emit(
            &SubagentProgressEvent {
                iteration,
                usage: Some(usage.clone()),
                text: text.into(),
                ..self.progress("usage")
            }
            .into(),
        );
        let read = |k: &str| {
            usage
                .get(k)
                .filter(|v| truthy(v))
                .and_then(|v| v.as_i64().or_else(|| v.as_str()?.parse().ok()))
        };
        let input = read("input_tokens")
            .or_else(|| read("prompt_tokens"))
            .unwrap_or(0);
        let output = read("output_tokens")
            .or_else(|| read("completion_tokens"))
            .unwrap_or(0);
        let mut s = self.state.lock();
        s._usage_sequence += 1;
        s._last_input_tokens = input;
        s._spent_tokens += read("total_tokens").unwrap_or(input + output);
    }
    pub async fn _call_model(&self) -> Result<(String, Vec<JsonMap>), String> {
        let on_chunk = self.progress("chunk");
        let iteration = self.state.lock().iterations - 1;
        let sink = self.event_sink.clone();
        let forbid_text = self.schema.is_none();
        let error = Arc::new(Mutex::new(None));
        let fail = error.clone();
        let (abort, registration) = AbortHandle::new_pair();
        let callback = Arc::new(move |text: &str| {
            if fail.lock().is_some() {
                return;
            }
            if forbid_text {
                if let Err(err) = _reject_text_tool_calls(text) {
                    *fail.lock() = Some(err);
                    abort.abort();
                    return;
                }
            }
            sink.emit(
                &SubagentProgressEvent {
                    text: text.into(),
                    iteration,
                    ..on_chunk.clone()
                }
                .into(),
            );
        });
        let response = Abortable::new(
            self.model_access.request(
                ModelSelection {
                    provider_id: self.provider_id.clone(),
                    model_id: self.model_id.clone(),
                    ..Default::default()
                },
                self._pruned_messages()?,
                self._tools_schema(),
                Some(callback),
                Some(self.event_sink.clone()),
                json!({"reasoning_effort":self.effort}).as_object().cloned(),
            ),
            registration,
        )
        .await;
        if let Some(e) = error.lock().take() {
            return Err(format!("_TextToolCallError: {e}"));
        }
        let response = response.map_err(|_| "interrupted".to_owned())??;
        if let Some(first) = &self.first_response {
            first.set()
        }
        let text = content_to_text(&response.content);
        self._track_usage(&response.usage_metadata, &text);
        if forbid_text {
            _reject_text_tool_calls(&text).map_err(|e| format!("_TextToolCallError: {e}"))?
        }
        Ok((text, response.tool_calls.clone()))
    }
    pub async fn _call_model_with_correction(&self) -> Result<(String, Vec<JsonMap>), String> {
        for _ in 0..2 {
            match self._call_model().await {
                Err(e) if e.starts_with("_TextToolCallError: ") => {
                    let correction=runtime_user_message("tool_call_format",concat!("Your previous response printed tool-call markup or a JSON envelope as text instead of calling a tool. ","Call the available functions through the native tool-call channel. Do not print XML tags, tool JSON ","or invented batching wrappers. If the task is complete, return ordinary text with the required final-answer headings"))?;
                    let iteration = {
                        let mut s = self.state.lock();
                        s.messages.push(correction.into());
                        s.iterations - 1
                    };
                    self.event_sink.emit(
                        &SubagentProgressEvent {
                            iteration,
                            ..self.progress("chunk")
                        }
                        .into(),
                    );
                }
                result => return result,
            }
        }
        self._call_model().await
    }
    pub async fn _execute_tool_calls(&self, calls: &[ToolCall]) -> LoopResult<Vec<ToolResult>> {
        let mut results = Vec::new();
        let available: HashMap<_, _> = self
            .catalog
            .descriptors(AgentMode::PLANNING)
            .into_iter()
            .map(|d| (d.name.clone(), d))
            .collect();
        for mut call in calls.iter().cloned() {
            if self.control.cancel_requested() {
                break;
            }
            if self.role == "scout" {
                self.state.lock()._scout_tool_calls += 1
            }
            let failure = |output: String| ToolResult {
                name: call.tool_name.clone(),
                status: "error".into(),
                output,
                exit_code: 1,
                command: call.command.clone(),
                ..Default::default()
            };
            let rejected = |output: String| {
                let result = failure(output);
                let iteration = self.state.lock().iterations - 1;
                for kind in ["tool_started", "tool_finished"] {
                    self.event_sink.emit(
                        &SubagentProgressEvent {
                            call: Some(call.clone()),
                            result: (kind == "tool_finished").then(|| result.clone()),
                            iteration,
                            ..self.progress(kind)
                        }
                        .into(),
                    );
                }
                result
            };
            let Some(descriptor) = available
                .get(&call.tool_name)
                .filter(|_| role_has_tool(&self.role, &call.tool_name, self.preset.as_ref()))
            else {
                results.push(rejected(format!(
                    "Tool '{}' is not available for subagents",
                    call.tool_name
                )));
                continue;
            };
            if self.role == "scout" && descriptor.category != "control" {
                let key = (call.tool_name.clone(), call.args.clone());
                let mut s = self.state.lock();
                if s._scout_calls.contains(&key) {
                    drop(s);
                    results.push(rejected("Duplicate scout tool call. Use the previous result and return findings when sufficient".into()));
                    continue;
                }
                s._scout_calls.push(key);
            }
            let command = call
                .args
                .get("command")
                .and_then(Value::as_str)
                .unwrap_or("");
            if descriptor.category == "process" && _is_git_shell_command(command) {
                let allowed = if self.role == "verify" {
                    _safe_merge_git_command(command, true)
                } else if let Some(lease) = self.lease.as_ref().filter(|_| self.role == "merge") {
                    resolve_non_strict(Path::new(&self.working_dir)).map_err(|e| e.to_string())?
                        == resolve_non_strict(&lease.path).map_err(|e| e.to_string())?
                        && _safe_merge_git_command(command, false)
                } else {
                    false
                };
                if !allowed {
                    results.push(rejected("Git is restricted to read-only verify operations and safe merge-role operations".into()));
                    continue;
                }
            }
            let mut execution_dir = PathBuf::from(&self.working_dir);
            if descriptor.category == "process" {
                if let Some(requested_dir) = call.args.get("cwd") {
                    let requested = requested_dir
                        .as_str()
                        .map(Path::new)
                        .filter(|p| self.role == "verify" && p.is_absolute());
                    if let Some(path) = requested.filter(|p| {
                        resolve_non_strict(p)
                            .is_ok_and(|resolved| self.allowed_verify_cwds.contains(&resolved))
                    }) {
                        execution_dir = path.to_owned();
                    } else {
                        results.push(rejected(
                            "cwd is only available to verify for authorized dependency worktrees"
                                .into(),
                        ));
                        continue;
                    }
                }
            }
            if descriptor.category == "process" {
                call.args.shift_remove("cwd");
            }
            if descriptor.policy.background_capable {
                call.args.insert("background".into(), false.into());
            }
            self.state
                .lock()
                .changes
                .before_tool(&call, descriptor.policy.streamed_write_capable)
                .map_err(|e| e.to_string())?;
            let iteration = self.state.lock().iterations - 1;
            if descriptor.category != "control" {
                self.event_sink.emit(
                    &SubagentProgressEvent {
                        call: Some(call.clone()),
                        worktree: self.lease.as_ref().map(|lease| lease.path.clone()),
                        iteration,
                        ..self.progress("tool_started")
                    }
                    .into(),
                );
            }
            let start = Instant::now();
            let mut result = self
                .executor
                .try_execute(call.clone(), &execution_dir)
                .await
                .unwrap_or_else(|e| {
                    failure(format!("Tool crashed: {}", error_text("RuntimeError", e)))
                });
            for effect in &result.effects {
                if effect
                    .metadata
                    .get("resource_type")
                    .is_some_and(|v| v == "filesystem")
                    && matches!(effect.kind.as_str(), "create" | "modify" | "delete")
                {
                    let path = std::path::absolute(execution_dir.join(&effect.resource))
                        .map_err(|e| e.to_string())?;
                    self.state
                        .lock()
                        .files_changed
                        .insert(path.to_string_lossy().into_owned());
                }
            }
            self._prepare_tool_result(&mut result);
            if self.role == "verify"
                && verification_check_tool(&call.tool_name)
                && result.status == "ok"
            {
                self.state.lock().observed_checks += 1
            }
            if descriptor.category != "control" {
                self.event_sink.emit(
                    &SubagentProgressEvent {
                        call: Some(call),
                        result: Some(result.clone()),
                        worktree: self.lease.as_ref().map(|lease| lease.path.clone()),
                        elapsed: start.elapsed().as_secs_f64(),
                        iteration,
                        ..self.progress("tool_finished")
                    }
                    .into(),
                );
            }
            results.push(result)
        }
        Ok(results)
    }
    pub fn _truncate_tool_output(text: &str, limit: usize) -> String {
        let length = text.chars().count();
        if length <= limit {
            return text.into();
        }
        let half = limit / 2;
        let head: String = text.chars().take(half).collect();
        let tail: String = text
            .chars()
            .skip(if half == 0 { 0 } else { length - half })
            .collect();
        format!("{head}\n... [{length} chars, truncated] ...\n{tail}")
    }
    pub fn _prepare_tool_result(&self, result: &mut ToolResult) {
        crate::tools::shell_output::prepare(result);
        if result.model_output.is_some() {
            return;
        }
        let mut content = if result.name == "read" || result.full_content {
            result.output.clone()
        } else {
            Self::_truncate_tool_output(&result.output, 30000)
        };
        if result.status == "error" {
            content = format!("[error exit={}]\n{content}", result.exit_code)
        }
        result.model_output = Some(content)
    }
    pub fn _append_tool_results_native(&self, tool_calls: &[JsonMap], results: &mut [ToolResult]) {
        let mut buckets: HashMap<String, VecDeque<&mut ToolResult>> = HashMap::new();
        for result in results {
            buckets
                .entry(result.name.clone())
                .or_default()
                .push_back(result);
        }
        for call in tool_calls {
            let name = call
                .get("name")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or("shell");
            let content = if let Some(result) = buckets.get_mut(name).and_then(VecDeque::pop_front)
            {
                self._prepare_tool_result(result);
                result.model_output.clone().unwrap_or_default()
            } else {
                format!("No result for tool {name}")
            };
            let id = call.get("id").and_then(Value::as_str).unwrap_or("");
            self.state
                .lock()
                .messages
                .push(ToolMessage::with_call(content, id, name).into());
        }
    }
    pub async fn run(
        self: &Arc<Self>,
        system_prompt: Option<String>,
        enforce_role_contract: bool,
    ) -> LoopResult<WorkerResponse> {
        let system_prompt = match system_prompt {
            Some(s) => s,
            None => self._build_system_prompt()?,
        };
        {
            let mut s = self.state.lock();
            s.messages.push(SystemMessage::new(system_prompt).into());
            s.messages
                .push(HumanMessage::new(self.prompt.as_str()).into());
        }
        self._run_kernel(enforce_role_contract).await
    }
    pub async fn _run_kernel(
        self: &Arc<Self>,
        enforce_role_contract: bool,
    ) -> LoopResult<WorkerResponse> {
        let guard = if let Some(schema) = &self.schema {
            Guard::Structured(StructuredOutputGuard::new(
                response_validator(schema).map_err(|e| error_text("ValueError", e))?,
            ))
        } else if enforce_role_contract {
            let goal_ids = (self.role == "verify")
                .then(|| self.goal_items.iter().map(|p| p.0.clone()).collect());
            Guard::Role(FinalAnswerGuard {
                role: self.role.clone(),
                goal_ids,
                code: self.code,
                ..Default::default()
            })
        } else {
            Guard::None
        };
        let adapter = Arc::new(Adapter {
            runner: self.clone(),
            guard: Mutex::new(guard),
        });
        let runner = self.clone();
        let catalog = ToolCatalogView {
            get_schemas: Arc::new(move || {
                runner
                    .catalog
                    .descriptors(AgentMode::PLANNING)
                    .into_iter()
                    .filter(|descriptor| {
                        role_has_tool(&runner.role, &descriptor.name, runner.preset.as_ref())
                    })
                    .collect()
            }),
        };
        let profile = RunProfile {
            name: "subagent".into(),
            model: adapter.clone(),
            executor: adapter.clone(),
            policy: adapter.clone(),
            conversation: adapter.clone(),
            has_tool_results: None,
        };
        let outcome = match ModelToolLoop
            .run(&profile, &catalog, RunBudget::default())
            .await
        {
            Err(LoopError::Cancelled) => return Err(LoopError::Cancelled),
            Err(error) => {
                let message = error_text("RuntimeError", error);
                let (emit, iterations, iteration, elapsed) = {
                    let s = self.state.lock();
                    (
                        s.emit_terminal_event,
                        s.iterations,
                        (s._active_iteration - 1).max(0),
                        s.activity_start_time.elapsed().as_secs_f64(),
                    )
                };
                if emit {
                    self.event_sink.emit(
                        &SubagentProgressEvent {
                            text: message.clone(),
                            iteration,
                            elapsed,
                            ..self.progress("error")
                        }
                        .into(),
                    )
                }
                return Ok((String::new(), iterations, Some(message)));
            }
            Ok(outcome) => outcome,
        };
        let mut final_text = content_to_text(&outcome.response.content).trim().to_owned();
        let error = if matches!(outcome.stop_reason.as_str(), "wall" | "context" | "timeout") {
            Some(format!("budget:{}", outcome.stop_reason))
        } else {
            if let Guard::Structured(g) = &*adapter.guard.lock() {
                self.state.lock().output = g.output.clone()
            }
            None
        };
        if self.role == "scout" && self.code {
            final_text = expand_scout_ranges(
                &final_text,
                self.executor.as_ref(),
                Path::new(&self.working_dir),
            )
            .await
        }
        let (emit, elapsed) = {
            let s = self.state.lock();
            (
                s.emit_terminal_event,
                s.activity_start_time.elapsed().as_secs_f64(),
            )
        };
        if emit {
            let kind = if error.is_some() { "error" } else { "done" };
            self.event_sink.emit(
                &SubagentProgressEvent {
                    text: error.as_ref().unwrap_or(&final_text).clone(),
                    iteration: (outcome.iterations - 1).max(0),
                    elapsed,
                    ..self.progress(kind)
                }
                .into(),
            )
        }
        Ok((final_text, outcome.iterations, error))
    }
}
enum Guard {
    None,
    Role(FinalAnswerGuard),
    Structured(StructuredOutputGuard),
}
struct Adapter {
    runner: Arc<_ApiSubagentRunner>,
    guard: Mutex<Guard>,
}
impl ModelRequestPort for Adapter {
    fn request(
        &self,
        _schemas: Vec<ToolDescriptor>,
        iteration: i64,
    ) -> BoxFuture<'_, LoopResult<LoopResponse>> {
        Box::pin(async move {
            {
                let mut s = self.runner.state.lock();
                s.iterations = iteration;
                s._active_iteration = iteration;
            }
            let (mut text, native_calls) = match self.runner._call_model_with_correction().await {
                Err(e)
                    if e == "TimeoutError"
                        || e.starts_with("TimeoutError:")
                        || e.starts_with("asyncio.TimeoutError:") =>
                {
                    return Ok(LoopStop::new("timeout").into())
                }
                result => result?,
            };
            if self.runner.schema.is_none() {
                text = sanitize_response(&text)
            }
            let mut response = AIMessage::new(text);
            response.tool_calls = native_calls;
            Ok(response.into())
        })
    }
}
struct ToolThread<'a>(&'a dyn SubagentControlPort);
impl Drop for ToolThread<'_> {
    fn drop(&mut self) {
        self.0.set_in_tool_thread(false)
    }
}
impl ToolExecutionPort for Adapter {
    fn execute<'a>(&'a self, calls: &'a [ToolCall]) -> BoxFuture<'a, LoopResult<Vec<ToolResult>>> {
        Box::pin(async move {
            self.runner.control.set_in_tool_thread(true);
            let guard = ToolThread(self.runner.control.as_ref());
            let results = self.runner._execute_tool_calls(calls).await?;
            drop(guard);
            if self.runner.control.cancel_requested() {
                return Err(LoopError::Cancelled);
            }
            Ok(results)
        })
    }
}
impl ConversationPort for Adapter {
    fn append_assistant(&self, response: &AIMessage) -> LoopResult<()> {
        self.runner
            .state
            .lock()
            .messages
            .push(response.clone().into());
        Ok(())
    }
    fn append_assistant_only(&self, _response: &AIMessage) -> LoopResult<()> {
        let message = match &*self.guard.lock() {
            Guard::None => None,
            Guard::Role(g) => g.pending_message.clone(),
            Guard::Structured(g) => g.pending_message.clone(),
        }
        .unwrap_or_default();
        let r = &self.runner;
        r.state
            .lock()
            .messages
            .push(runtime_user_message("final_answer_format", &message)?.into());
        r.diagnostics.record(
            "WARNING",
            "subagent.final_answer_format",
            &message,
            json!({"run_id":r.run_id,"index":r.index,"role":r.role})
                .as_object()
                .unwrap(),
        );
        Ok(())
    }
    fn append_tool_results(
        &self,
        native_calls: &[JsonMap],
        results: &mut [ToolResult],
        _calls: &[ToolCall],
    ) -> LoopResult<()> {
        self.runner
            ._append_tool_results_native(native_calls, results);
        Ok(())
    }
}
impl LoopPolicy for Adapter {
    fn before_request(&self, iteration: i64) -> LoopResult<Option<LoopStop>> {
        let r = &self.runner;
        {
            let mut s = r.state.lock();
            if s.activity_start_time.elapsed().as_secs_f64() > r.max_wall_sec {
                return Ok(Some(LoopStop::new("wall")));
            }
            if s._last_input_tokens > r.max_context_tokens {
                return Ok(Some(LoopStop::new("context")));
            }
            s.iterations = iteration;
        }
        r.event_sink.emit(
            &SubagentProgressEvent {
                iteration: iteration - 1,
                ..r.progress("iteration")
            }
            .into(),
        );
        Ok(None)
    }
    fn should_continue(&self, response: &AIMessage, calls: &mut Vec<ToolCall>) -> LoopResult<bool> {
        let text = content_to_text(&response.content);
        let called_tools = !calls.is_empty();
        match &mut *self.guard.lock() {
            Guard::None => Ok(called_tools),
            Guard::Role(g) => g.should_continue(&text, called_tools),
            Guard::Structured(g) => g.should_continue(&text, called_tools),
        }
        .map_err(|e| LoopError::Failed(error_text("ValueError", e)))
    }
    fn after_tools(
        &self,
        _response: &mut AIMessage,
        _calls: &[ToolCall],
        _results: &[ToolResult],
    ) -> LoopResult<Option<LoopStop>> {
        if self.runner.role == "scout" {
            let mut s = self.runner.state.lock();
            let n = s._scout_tool_calls;
            if n >= s._scout_next_reminder_at {
                s.messages.push(runtime_user_message("scout_tool_limit",&format!("You have requested {n} tools. Stop investigating now and return your findings in the required final-answer format. Use the evidence already collected; if anything remains uncertain, report that limitation instead of expanding the search."))?.into());
                while n >= s._scout_next_reminder_at {
                    s._scout_next_reminder_at += 10
                }
            }
        }
        Ok(None)
    }
}
fn apply_outcome(
    result: &mut SubagentResult,
    outcome: crate::core::models::workspace::WorkspaceOutcome,
) {
    result.commit_sha = Some(outcome.commit_sha);
    result.commits_count = outcome.commits_count;
    result.files_changed = outcome.files_changed;
    result.diff_stat = outcome.diff_stat;
    result.has_changes = outcome.has_changes;
}
pub fn _finalize_subagent(
    result: &mut SubagentResult,
    task: &SubagentTask,
    lease: Option<&WorkspaceLease>,
    provisioner: &dyn WorkspaceProvisioner,
) {
    let Some(lease) = lease else { return };
    result.branch = Some(lease.branch.clone());
    result.worktree_path = Some(lease.path.to_string_lossy().into_owned());
    let prompt = if result.error.as_ref().is_some_and(|e| !e.is_empty()) {
        ""
    } else {
        &task.prompt
    };
    match provisioner.finalize(lease, prompt, result.error.is_some()) {
        Ok(outcome) => apply_outcome(result, outcome),
        Err(error) => {
            let mut message = format!(
                "Workspace finalization failed: {}",
                error_text("RuntimeError", error)
            );
            if let Err(e) = provisioner.release(lease) {
                message.push_str(&format!(
                    "\nWorkspace release failed: {}",
                    error_text("RuntimeError", e)
                ))
            }
            result.error = Some(message);
        }
    }
}
pub type MergeDependencies = Arc<
    dyn Fn(
            Vec<WorkspaceLease>,
            Vec<SubagentResult>,
        ) -> BoxFuture<'static, LoopResult<WorkspaceLease>>
        + Send
        + Sync,
>;
pub type WorkerLeases = Arc<Mutex<Vec<Option<WorkspaceLease>>>>;

pub const MAX_SUBAGENT_CONCURRENCY: i64 = 50;

#[derive(Clone)]
pub struct RunApiSubagentsOptions {
    pub tasks: Vec<SubagentTask>,
    pub proof: String,
    pub default_provider_id: String,
    pub default_model_id: String,
    pub event_sink: Arc<dyn EventSink>,
    pub run_id: String,
    pub controls: Vec<Arc<dyn SubagentControlPort>>,
    pub max_concurrency: i64,
    pub leases: WorkerLeases,
    pub project_root: String,
    pub dependencies: SubagentDependencies,
    pub store: Arc<dyn SubagentStore>,
    pub merge_dependencies: Option<MergeDependencies>,
    pub previous_tasks: Vec<SubagentTask>,
    pub previous_results: Option<HashMap<usize, SubagentResult>>,
    pub workspace_sources: HashMap<usize, Vec<WorkspaceLease>>,
    pub cached_results: HashMap<usize, SubagentResult>,
}
impl RunApiSubagentsOptions {
    fn incremental(&self) -> bool {
        self.previous_results.is_some()
    }
    fn offset(&self) -> usize {
        self.previous_tasks.len()
    }
    fn error_result(&self, index: usize, error: String, status: &str) -> SubagentResult {
        let task = &self.tasks[index];
        let global_index = (self.offset() + index) as i64;
        self.event_sink.emit(
            &SubagentProgressEvent {
                run_id: self.run_id.clone(),
                index: global_index,
                kind: "error".into(),
                text: error.clone(),
                ..Default::default()
            }
            .into(),
        );
        SubagentResult {
            task_index: global_index,
            error: Some(error),
            status: status.into(),
            phase: task.phase.clone().unwrap_or_default(),
            label: task.label.clone().unwrap_or_default(),
            ..Default::default()
        }
    }
    async fn record(&self, mut result: SubagentResult) -> LoopResult<SubagentResult> {
        let index = result.task_index as usize - self.offset();
        let task = &self.tasks[index];
        let provisioner = &self.dependencies.provisioner;
        let lease = self.leases.lock()[index].clone();
        if let Some(lease) = &lease {
            result
                .changed_ranges
                .extend(provisioner.changed_ranges(lease)?);
            if !self.incremental() && task.role == "verify" {
                for &number in &task.depends_on {
                    let Some(source) = number
                        .checked_sub(1)
                        .and_then(|n| usize::try_from(n).ok())
                        .filter(|&n| self.tasks.get(n).is_some_and(|t| t.role == "implement"))
                    else {
                        continue;
                    };
                    let source_lease = self.leases.lock()[source].clone();
                    let Some(source_lease) = source_lease else {
                        continue;
                    };
                    match provisioner.has_uncommitted_changes(&source_lease) {
                        Ok(false) => continue,
                        Ok(true) => {
                            result.error = Some(format!(
                                "Verifier modified implementation worktree of task {number}"
                            ))
                        }
                        Err(e) => {
                            result.error =
                                Some(format!("Verification workspace inspection failed: {e}"))
                        }
                    }
                    result.status = "error".into();
                    break;
                }
            }
            result.branch = Some(lease.branch.clone());
            result.worktree_path = Some(lease.path.to_string_lossy().into_owned());
            match provisioner.checkpoint(
                lease,
                &task.prompt,
                result.status != "ok" || task.role == "verify",
            ) {
                Ok(outcome) => {
                    apply_outcome(&mut result, outcome);
                    if task.role == "verify" && result.has_changes {
                        result.error = Some("Verifier modified its read-only workspace".into());
                        result.status = "error".into();
                    }
                }
                Err(e) => {
                    result.error = Some(format!(
                        "Workspace checkpoint failed: {}",
                        error_text("RuntimeError", e)
                    ));
                    result.status = "error".into();
                }
            }
        }
        if result.status != "ok" {
            result.output = Value::Null;
        }
        if self.incremental()
            && task.role == "verify"
            && task.schema.is_none()
            && (result.verdict.is_none() || result.status != "ok")
        {
            result.verdict = Some("fail".into());
        }
        self.store
            .append(result.clone(), (self.offset() + self.tasks.len()) as i64)
            .await?;
        Ok(result)
    }
    async fn run_one(
        &self,
        runner: Arc<_ApiSubagentRunner>,
        system_prompt: String,
        warmup_index: usize,
        first_response: Arc<FinishEvent>,
        semaphore: Arc<tokio::sync::Semaphore>,
        registration: futures::future::AbortRegistration,
    ) -> LoopResult<SubagentResult> {
        let task = &self.tasks[runner.index as usize - self.offset()];
        let incremental = self.incremental();
        let work = async {
            if runner.control.cancel_requested() {
                return Err(LoopError::Cancelled);
            }
            self.event_sink.emit(&runner.progress("queued").into());
            if !first_response.is_set() && runner.index as usize != warmup_index {
                first_response.wait().await;
            }
            let _slot = semaphore.acquire().await.map_err(|e| e.to_string())?;
            model_request_scope(MIN_SUBAGENT_NETWORK_TIMEOUT, async {
                self.event_sink.emit(&runner.progress("started").into());
                Ok(runner
                    .run(Some(system_prompt), !(incremental && task.role == "verify"))
                    .await)
            })
            .await?
        };
        let (text, iterations, mut error, emit_error) =
            match Abortable::new(work, registration).await {
                Ok(Ok((text, n, error))) => (text, n, error, false),
                Err(_) | Ok(Err(LoopError::Cancelled)) => (
                    String::new(),
                    runner.state.lock().iterations,
                    Some("interrupted".to_owned()),
                    true,
                ),
                Ok(Err(e)) => (
                    String::new(),
                    runner.state.lock().iterations,
                    Some(error_text("RuntimeError", e)),
                    true,
                ),
            };
        let mut status = if error.as_ref().is_some_and(|e| !e.is_empty()) {
            "error"
        } else {
            "ok"
        };
        if incremental && runner.control.cancel_requested() {
            status = "cancelled";
            error = Some("interrupted".into());
        }
        let mut result = {
            let s = runner.state.lock();
            SubagentResult {
                task_index: runner.index,
                response: text,
                iterations,
                error,
                status: status.into(),
                changed_ranges: s.changes.report().map_err(|e| e.to_string())?,
                files_changed: s.files_changed.iter().cloned().collect(),
                elapsed: s.activity_start_time.elapsed().as_secs_f64(),
                model_label: runner.model_id.clone(),
                phase: task.phase.clone().unwrap_or_default(),
                label: task.label.clone().unwrap_or_default(),
                tokens: s._spent_tokens,
                output: s.output.clone(),
                ..Default::default()
            }
        };
        if incremental && task.role == "verify" && task.schema.is_none() {
            let (verdict, criteria, _) = assess_verification(
                &result.response,
                &runner.goal_items,
                runner.state.lock().observed_checks,
                status == "ok",
            );
            result.verdict = Some(verdict.into());
            result.criterion_results = criteria;
        }
        let result = self.record(result).await?;
        if emit_error || incremental {
            let kind = if result.error.as_ref().is_some_and(|e| !e.is_empty()) {
                "error"
            } else {
                "done"
            };
            self.event_sink.emit(
                &SubagentProgressEvent {
                    text: result.error.as_ref().unwrap_or(&result.response).clone(),
                    elapsed: result.elapsed,
                    ..runner.progress(kind)
                }
                .into(),
            );
        }
        Ok(result)
    }
}

struct Warmup(Option<Arc<FinishEvent>>);
impl Drop for Warmup {
    fn drop(&mut self) {
        if let Some(event) = self.0.take() {
            event.set()
        }
    }
}
struct ActiveGroup {
    jobs: Vec<(Arc<dyn SubagentControlPort>, tokio::task::AbortHandle)>,
    incremental: bool,
}
impl Drop for ActiveGroup {
    fn drop(&mut self) {
        for (control, job) in &self.jobs {
            if !job.is_finished() {
                if self.incremental {
                    control.request_cancel();
                } else {
                    job.abort();
                }
            }
            control.bind_task(None);
        }
    }
}

pub async fn run_api_subagents(options: RunApiSubagentsOptions) -> LoopResult<Vec<SubagentResult>> {
    let options = Arc::new(options);
    let params = options.as_ref();
    let dependencies = &params.dependencies;
    let tasks = &params.tasks;
    let incremental = params.incremental();
    let offset = params.offset();
    if params.controls.len() < tasks.len() || params.leases.lock().len() < tasks.len() {
        return Err("Missing task control or workspace lease".into());
    }
    let mut results: HashMap<usize, SubagentResult> = params
        .cached_results
        .iter()
        .filter_map(|(&k, v)| k.checked_sub(offset).map(|key| (key, v.clone())))
        .collect();
    let all_tasks: Vec<_> = params.previous_tasks.iter().chain(tasks).cloned().collect();
    let mut run_presets = Vec::new();
    for task in tasks {
        let mut preset = task.preset_snapshot.clone();
        if let Some(name) = task.preset.as_deref().filter(|s| !s.is_empty()) {
            if preset.is_none() {
                preset = dependencies.preset_service.load(name)?;
            }
            if preset
                .as_ref()
                .is_none_or(|p| p.name != name || p.base != task.role)
            {
                return Err(format!(
                    "Preset {} is unavailable or has changed base role",
                    string_repr(name)
                )
                .into());
            }
        }
        run_presets.push(preset);
    }
    let (max_context_tokens, max_wall_sec) = subagent_budgets(tasks.len() as i64);
    let max_concurrency = if params.max_concurrency <= 0 {
        MAX_SUBAGENT_CONCURRENCY
    } else {
        params.max_concurrency.min(MAX_SUBAGENT_CONCURRENCY)
    };
    let semaphore = Arc::new(tokio::sync::Semaphore::new(max_concurrency as usize));
    let first_response = Arc::new(FinishEvent::new());
    if tasks.len() <= 1 || tasks[0].phase_index == 0 {
        first_response.set()
    }
    let (graph, waves) = if incremental {
        (
            Default::default(),
            vec![TaskWave {
                task_indexes: (0..tasks.len()).collect(),
            }],
        )
    } else {
        let scheduler = &dependencies.scheduler;
        match scheduler
            .build_graph(tasks)
            .and_then(|graph| scheduler.waves(&graph).map(|waves| (graph, waves)))
        {
            Ok(v) => v,
            Err(e) => {
                let mut failed = Vec::new();
                for index in 0..tasks.len() {
                    failed.push(
                        params
                            .record(params.error_result(
                                index,
                                format!("Dependency setup failed: {e}"),
                                "error",
                            ))
                            .await?,
                    );
                }
                return Ok(failed);
            }
        }
    };
    for wave in waves {
        let mut workers = Vec::new();
        for index in wave.task_indexes {
            if results.contains_key(&index) {
                continue;
            }
            let task = &tasks[index];
            let global = offset + index;
            let context = params.previous_results.as_ref().unwrap_or(&results);
            let dependency_indexes: Vec<usize> = if incremental {
                task.depends_on
                    .iter()
                    .map(|n| usize::try_from(*n - 1).map_err(|_| "invalid dependency index"))
                    .collect::<Result<_, _>>()?
            } else {
                let mut v: Vec<_> = graph.dependencies[index].iter().copied().collect();
                v.sort_unstable();
                v
            };
            let blocked: Vec<_> = dependency_indexes
                .iter()
                .filter(|d| context.get(d).is_none_or(|r| r.status != "ok"))
                .map(|d| (d + 1).to_string())
                .collect();
            if !blocked.is_empty() {
                let result = params.error_result(
                    index,
                    format!("dependency_failed:{}", blocked.join(",")),
                    "skipped",
                );
                results.insert(index, params.record(result).await?);
                continue;
            }
            let preset = run_presets[index].clone();
            let (provider_id, model_id) = resolve_subagent_task_model(
                task.model.as_deref(),
                task.provider.as_deref(),
                preset.as_ref().and_then(|p| p.model.as_deref()),
                Some(&task.role),
                task.model_route.as_deref(),
                &params.default_provider_id,
                &params.default_model_id,
                &dependencies.routes,
                &dependencies.providers,
                preset.as_ref().and_then(|p| p.provider.as_deref()),
            );
            let mut dependency_context =
                dependencies
                    .scheduler
                    .dependency_context(task, context, Some(&all_tasks));
            let mut sources = Vec::new();
            if task.role == "verify" {
                for &d in &task.depends_on {
                    if let Some(source) = all_tasks
                        .get((d - 1) as usize)
                        .filter(|t| t.role == "implement")
                    {
                        sources.push((d as usize, source))
                    }
                }
            }
            sources.push((global + 1, task));
            let goal_items = sources
                .into_iter()
                .flat_map(|(number, t)| {
                    t.acceptance.iter().enumerate().map(move |(i, criterion)| {
                        (format!("{number}.{}", i + 1), criterion.clone())
                    })
                })
                .collect();
            let mut verify_worktrees = Vec::new();
            let mut lease = params.leases.lock()[index].clone();
            if let Some(current) = &lease {
                let implementation_dependencies: Vec<usize> =
                    if !incremental && !params.controls[index].cancel_requested() {
                        dependency_indexes
                            .iter()
                            .copied()
                            .filter(|&d| tasks[d].role == "implement")
                            .collect()
                    } else {
                        vec![]
                    };
                let source_leases = if incremental {
                    params
                        .workspace_sources
                        .get(&global)
                        .cloned()
                        .unwrap_or_default()
                } else {
                    let leases = params.leases.lock();
                    implementation_dependencies
                        .iter()
                        .filter_map(|&d| leases[d].clone())
                        .collect()
                };
                if !source_leases.is_empty() {
                    let inherited: LoopResult<WorkspaceLease> = async {
                        if let Some(merge) = params
                            .merge_dependencies
                            .as_ref()
                            .filter(|_| !incremental && source_leases.len() > 1)
                        {
                            let merged = merge(
                                source_leases.clone(),
                                implementation_dependencies
                                    .iter()
                                    .map(|d| results[d].clone())
                                    .collect(),
                            )
                            .await?;
                            Ok(dependencies.provisioner.inherit(current, &[merged])?)
                        } else {
                            Ok(dependencies.provisioner.inherit(current, &source_leases)?)
                        }
                    }
                    .await;
                    let inherited = match inherited {
                        Ok(v) => v,
                        Err(LoopError::Cancelled) => return Err(LoopError::Cancelled),
                        Err(e) => {
                            let message = format!(
                                "dependency_workspace_failed: {}",
                                error_text("RuntimeError", e)
                            );
                            let result = params.error_result(index, message, "error");
                            results.insert(index, params.record(result).await?);
                            continue;
                        }
                    };
                    if !incremental && task.role == "verify" {
                        verify_worktrees = source_leases
                            .iter()
                            .map(|s| s.path.to_string_lossy().into_owned())
                            .collect();
                        let paths = implementation_dependencies
                            .iter()
                            .zip(&source_leases)
                            .map(|(n, s)| {
                                format!(
                                    "task {}: branch {}, worktree {}",
                                    n + 1,
                                    s.branch,
                                    s.path.display()
                                )
                            })
                            .collect::<Vec<_>>()
                            .join("; ");
                        dependency_context.push_str(&format!("\n\nVerification workspace (integrated predecessors): {}\nIndividual implementation worktrees: {paths}",inherited.path.display()));
                    }
                    params.leases.lock()[index] = Some(inherited.clone());
                    lease = Some(inherited);
                }
            }
            let control = params.controls[index].clone();
            let runner = _ApiSubagentRunner::new(WorkerOptions {
                index: global as i64,
                prompt: task.prompt.clone(),
                provider_id,
                model_id,
                proof: params.proof.clone(),
                event_sink: params.event_sink.clone(),
                run_id: params.run_id.clone(),
                control: control.clone(),
                lease,
                role: task.role.clone(),
                project_root: params.project_root.clone(),
                model_access: dependencies.model_access.clone(),
                prompt_assembler: (dependencies.prompt_assembler_factory)(),
                prompt_builder: dependencies.prompt_builder.clone(),
                build_system_extension: dependencies.build_system_extension.clone(),
                catalog: dependencies.catalog.clone(),
                executor: (dependencies.executor_factory)(control, &task.role, preset.as_ref()),
                store: params.store.clone(),
                dep_context: dependency_context,
                brief: task.brief.clone(),
                goal_items,
                preset,
                allowed_verify_cwds: verify_worktrees,
                effort: task.effort.clone(),
                code: task.code,
                max_context_tokens,
                max_wall_sec,
                foreground_timeout_seconds: dependencies.foreground_timeout_seconds,
                diagnostics: dependencies.diagnostics.clone(),
                first_response: Some(first_response.clone()),
                schema: task.schema.clone(),
            })?;
            if incremental {
                runner.state.lock().emit_terminal_event = false
            }
            let blocks = runner._system_prompt_blocks()?;
            workers.push((runner, blocks));
        }
        let mut block_counts = HashMap::<String, usize>::new();
        for (_, blocks) in &workers {
            for block in blocks.iter().collect::<HashSet<_>>() {
                *block_counts.entry(block.clone()).or_default() += 1;
            }
        }
        let warmup_index = if incremental {
            workers.first().map_or(offset, |w| w.0.index as usize)
        } else {
            offset
        };
        let mut group = ActiveGroup {
            jobs: vec![],
            incremental,
        };
        let mut jobs = Vec::new();
        for (runner, mut blocks) in workers {
            let index = runner.index as usize - offset;
            blocks.sort_by_key(|block| std::cmp::Reverse(block_counts[block]));
            let prompt = blocks.join("\n\n");
            let first = first_response.clone();
            let slots = semaphore.clone();
            let options = options.clone();
            let warmup = Warmup((runner.index as usize == warmup_index).then(|| first.clone()));
            let (cancel, registration) = AbortHandle::new_pair();
            let callback: Box<dyn Fn() + Send + Sync> = Box::new(move || cancel.abort());
            let control = params.controls[index].clone();
            control.bind_task(Some(Arc::new(callback)));
            let job = tokio::spawn(async move {
                let _warmup = warmup;
                options
                    .run_one(runner, prompt, warmup_index, first, slots, registration)
                    .await
            });
            group.jobs.push((control, job.abort_handle()));
            jobs.push((index, job));
        }
        let completed = futures::future::join_all(
            jobs.into_iter()
                .map(|(index, job)| async move { (index, job.await) }),
        )
        .await;
        drop(group);
        for (index, outcome) in completed {
            let result = match outcome {
                Ok(Ok(result)) => result,
                failed => {
                    let (message, status) = match failed {
                        Ok(Err(LoopError::Cancelled)) => (
                            String::from("interrupted"),
                            if incremental { "cancelled" } else { "error" },
                        ),
                        Err(e) if e.is_cancelled() => (
                            String::from("interrupted"),
                            if incremental { "cancelled" } else { "error" },
                        ),
                        Ok(Err(e)) => (error_text("RuntimeError", e), "error"),
                        Err(e) => (error_text("RuntimeError", e), "error"),
                        Ok(Ok(_)) => unreachable!(),
                    };
                    params
                        .record(params.error_result(index, message, status))
                        .await?
                }
            };
            results.insert(index, result);
        }
    }
    (0..tasks.len())
        .map(|i| {
            results
                .remove(&i)
                .ok_or_else(|| LoopError::Failed(format!("missing result for task {}", i + 1)))
        })
        .collect()
}
