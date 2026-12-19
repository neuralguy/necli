use clap::{Args, ValueEnum};

#[derive(Clone, Copy, Debug, Eq, PartialEq, ValueEnum)]
pub enum ReasoningEffort {
    Default,
    Low,
    Medium,
    High,
    Xhigh,
    Max,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, ValueEnum)]
pub enum RunMode {
    Agent,
    Swarm,
}

#[derive(Args, Clone, Debug)]
pub struct RunOptions {
    #[arg(num_args = 0..)]
    pub prompt: Vec<String>,
    #[arg(long, short, help = "Model id for this run")]
    pub model: Option<String>,
    #[arg(
        long,
        value_enum,
        ignore_case = true,
        help = "Reasoning effort for this run; default uses the provider default"
    )]
    pub effort: Option<ReasoningEffort>,
    #[arg(
        long = "max_tokens",
        allow_negative_numbers = true,
        value_parser = max_tokens,
        help = "Maximum output tokens for this run; 0 uses the provider default"
    )]
    pub max_tokens: Option<u64>,
    #[arg(
        long,
        value_enum,
        ignore_case = true,
        default_value = "agent",
        help = "Single-worker delegation or Rust workflows"
    )]
    pub mode: RunMode,
    #[arg(long, short, help = "Working directory, defaults to cwd")]
    pub workdir: Option<String>,
    #[arg(long, short = 'A', help = "API provider for this run")]
    pub api: Option<String>,
    #[arg(
        long,
        conflicts_with = "api",
        help = "OpenAI-compatible base URL for this run, without saving it"
    )]
    pub base_url: Option<String>,
    #[arg(
        long = "key",
        help = "API key for this run, without saving it (NECLI_API_KEY fallback)"
    )]
    pub api_key: Option<String>,
    #[arg(
        long = "json",
        conflicts_with = "full_json",
        help = "JSON output to stdout"
    )]
    pub json_output: bool,
    #[arg(long, help = "Full JSON report with model responses and tool calls")]
    pub full_json: bool,
    #[arg(long, short, help = "Suppress successful run output")]
    pub quiet: bool,
    #[arg(
        long,
        allow_negative_numbers = true,
        value_parser = command_timeout,
        help = "Global timeout in seconds"
    )]
    pub timeout: Option<f64>,
    #[arg(long, help = "Allow all tools without confirmation for this run")]
    pub allow_all: bool,
}

/// Match Click's IntRange and float coercion before entering the runtime.
pub(super) fn max_tokens(s: &str) -> Result<u64, String> {
    let n = parse_decimal_integer(s)
        .ok_or_else(|| format!("{} is not a valid integer range.", string_repr(s)))?;
    n.as_u64()
        .ok_or_else(|| format!("{n} is not in the range x>=0."))
}

fn command_timeout(s: &str) -> Result<f64, String> {
    parse_float(s).ok_or_else(|| format!("{} is not a valid float.", string_repr(s)))
}

/// Duration metadata follows round(seconds, 3), not a rounded intermediate
/// product: 0.0005, for instance, lies just above the binary halfway point.
pub(super) fn duration_seconds(value: f64) -> f64 {
    format!("{value:.3}").parse().unwrap_or(value)
}

use crate::interfaces::shared::formatting::{is_extended_whitespace, trim_whitespace};

impl RunOptions {
    pub fn full_prompt(&self, stdin_text: &str) -> Result<String, &'static str> {
        let prompt = self.prompt.join(" ");
        let mut full = trim_whitespace(&prompt).to_owned();
        let stdin_text = trim_whitespace(stdin_text);
        if !stdin_text.is_empty() {
            full.push_str("\n\n--- STDIN ---\n");
            full.push_str(stdin_text);
        }
        let full = trim_whitespace(&full);
        if full.is_empty() {
            return Err("empty prompt, pass it as an argument or through stdin");
        }
        Ok(full.into())
    }

    pub fn effective_key(&self, fallback: &str) -> String {
        let supplied = self.api_key.as_deref().unwrap_or("").trim();
        if supplied.is_empty() {
            fallback.trim().into()
        } else {
            supplied.into()
        }
    }
}

use super::{
    presenter::{summary_line, tool_progress_line},
    projection::HeadlessProjection,
};
use crate::core::{
    json_parser::{parse_decimal_integer, parse_float},
    model_mapper::{json_dumps, value_text, string_repr, truthy},
    models::events::AgentEvent,
};
use futures::{
    future::{BoxFuture, Shared},
    FutureExt,
};
use serde_json::json;
use std::{
    env,
    io::{self, IsTerminal, Read},
    path::{Component, Path, PathBuf},
    time::{Duration, Instant},
};

#[derive(Clone, Debug)]
pub struct RunCommandOutput {
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
}
impl RunCommandOutput {
    fn failure(error: &str, json_output: bool, code: i32) -> Self {
        if json_output {
            Self {
                code,
                stdout: format!(
                    "{}\n",
                    json_dumps(&json!({"ok":false,"error":error}), false)
                ),
                stderr: String::new(),
            }
        } else {
            Self {
                code,
                stdout: String::new(),
                stderr: format!("error: {error}\n"),
            }
        }
    }
}

pub struct HeadlessRunEvents<'a> {
    pub projection: HeadlessProjection,
    quiet: bool,
    output: &'a mut (dyn FnMut(&str) + Send),
}

impl HeadlessRunEvents<'_> {
    pub fn emit(&mut self, event: &AgentEvent) {
        self.projection.emit(event);
        if self.quiet {
            return;
        }
        if let AgentEvent::ToolFinished(event) = event {
            let mut detail = String::new();
            for key in ["path", "command", "query", "pattern", "url"] {
                if let Some(value) = event.call.args.get(key).filter(|v| truthy(v)) {
                    detail = value_text(value)
                        .split(is_extended_whitespace)
                        .filter(|s| !s.is_empty())
                        .collect::<Vec<_>>()
                        .join(" ");
                    break;
                }
            }
            if detail.chars().count() > 120 {
                detail = detail.chars().take(120).chain(['…']).collect();
            }
            let line = tool_progress_line(&event.call.tool_name, &detail, &event.result);
            (self.output)(&line);
        }
    }
}

/// A composition-owned headless invocation, scoped to one command.
pub trait HeadlessRun: Send {
    fn model_id(&self) -> &str;
    fn execute<'a>(
        &'a mut self,
        prompt: &'a str,
        workdir: &'a Path,
        events: &'a mut HeadlessRunEvents<'_>,
    ) -> BoxFuture<'a, Result<String, String>>;
    fn close(&mut self) -> BoxFuture<'_, Result<(), String>>;
}

/// Read piped input, but do not wait indefinitely on a quiet inherited pipe
/// when a positional prompt is already present.
pub fn read_stdin_if_piped(has_prompt: bool) -> io::Result<String> {
    let stdin = io::stdin();
    if stdin.is_terminal() || (has_prompt && !stdin_ready(&stdin)) {
        return Ok(String::new());
    }
    let mut buffer = Vec::new();
    stdin.lock().read_to_end(&mut buffer)?;
    Ok(trim_whitespace(&String::from_utf8_lossy(&buffer)).into())
}

#[cfg(unix)]
#[allow(unsafe_code)]
fn stdin_ready(stdin: &std::io::Stdin) -> bool {
    use std::os::fd::AsRawFd;
    let mut fd = libc::pollfd {
        fd: stdin.as_raw_fd(),
        events: libc::POLLIN,
        revents: 0,
    };
    // SAFETY: poll borrows one valid pollfd until the bounded poll returns.
    let result = unsafe { libc::poll(&mut fd, 1, 50) };
    result != 0
}
/// A disk file is ready without peeking; redirected pipes must have bytes.
#[doc(hidden)]
pub fn windows_stdin_ready_with(
    handle: *mut std::ffi::c_void,
    file_type: impl FnOnce(*mut std::ffi::c_void) -> u32,
    peek: impl FnOnce(*mut std::ffi::c_void, &mut u32) -> bool,
) -> bool {
    if file_type(handle) == 1 {
        return true;
    }
    let mut available = 0;
    peek(handle, &mut available) && available != 0
}

#[cfg(windows)]
#[allow(unsafe_code)]
fn stdin_ready(stdin: &std::io::Stdin) -> bool {
    use std::{ffi::c_void, os::windows::io::AsRawHandle};
    #[link(name = "kernel32")]
    extern "system" {
        fn GetFileType(handle: *mut c_void) -> u32;
        fn PeekNamedPipe(
            handle: *mut c_void,
            out: *mut c_void,
            size: u32,
            read: *mut u32,
            available: *mut u32,
            left: *mut u32,
        ) -> i32;
    }
    windows_stdin_ready_with(
        stdin.as_raw_handle(),
        // SAFETY: the OS owns stdin for the length of this query.
        |handle| unsafe { GetFileType(handle) },
        // SAFETY: the handle remains owned by stdin; only a valid byte-count
        // output pointer is passed to the non-reading probe.
        |handle, available| unsafe {
            PeekNamedPipe(
                handle,
                std::ptr::null_mut(),
                0,
                std::ptr::null_mut(),
                available,
                std::ptr::null_mut(),
            ) != 0
        },
    )
}
#[cfg(not(any(unix, windows)))]
fn stdin_ready(_: &std::io::Stdin) -> bool {
    false
}

fn absolute_workdir(path: Option<&str>) -> io::Result<PathBuf> {
    let input = Path::new(path.filter(|s| !s.is_empty()).unwrap_or("."));
    let absolute = if input.is_absolute() {
        input.to_path_buf()
    } else {
        env::current_dir()?.join(input)
    };
    let mut out = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            c => out.push(c),
        }
    }
    Ok(out)
}

pub async fn run_command(
    options: RunOptions,
    stdin: &str,
    factory: impl FnOnce(&RunOptions, &str) -> Result<Box<dyn HeadlessRun>, String>,
    stderr: &mut (dyn FnMut(&str) + Send),
) -> RunCommandOutput {
    let json_output = options.json_output || options.full_json;
    let usage_error = |error: &str| RunCommandOutput::failure(error, json_output, 2);
    let prompt = match options.full_prompt(stdin) {
        Ok(p) => p,
        Err(e) => return usage_error(e),
    };
    // Validate local inputs before allocating a runtime or applying transient
    // settings. Every successfully constructed run reaches close() below.
    let workdir = match absolute_workdir(options.workdir.as_deref()) {
        Ok(d) if d.is_dir() => d,
        Ok(d) => return usage_error(&format!("workdir does not exist: {}", d.display())),
        Err(e) => return usage_error(&e.to_string()),
    };
    let env_key = env::var("NECLI_API_KEY").unwrap_or_default();
    let mut run = match factory(&options, &options.effective_key(&env_key)) {
        Ok(r) => r,
        Err(e) => return usage_error(&e),
    };
    let mut events = HeadlessRunEvents {
        quiet: options.quiet,
        projection: HeadlessProjection::new(options.full_json),
        output: stderr,
    };
    let model = run.model_id().to_owned();
    let start = Instant::now();
    enum RunFailure {
        Timeout(f64),
        Execution(String),
        Interrupted,
    }
    let response = async {
        match options.timeout.filter(|v| *v != 0.0) {
            Some(t) if t <= 0.0 || t.is_nan() => Err(RunFailure::Timeout(t)),
            Some(t) if t.is_finite() => tokio::time::timeout(
                Duration::try_from_secs_f64(t).unwrap_or(Duration::MAX),
                run.execute(&prompt, &workdir, &mut events),
            )
            .await
            .map_err(|_| RunFailure::Timeout(t))?
            .map_err(RunFailure::Execution),
            _ => run
                .execute(&prompt, &workdir, &mut events)
                .await
                .map_err(RunFailure::Execution),
        }
    };
    let response = tokio::select! {
        result=response=>result,
        _=tokio::signal::ctrl_c()=>Err(RunFailure::Interrupted),
    };
    let close = run.close().await;
    if let Err(e) = close {
        return RunCommandOutput::failure(&e, json_output, 1);
    }
    let text = match response {
        Ok(text) => text,
        Err(RunFailure::Timeout(seconds)) => {
            // asyncio.wait_for timeouts become ClickException, whose non-JSON
            // message has a capital E. Ordinary _fail diagnostics stay lowercase.
            let error = format!(
                "timeout {}s exceeded",
                super::server::float_display(seconds)
            );
            if json_output {
                return RunCommandOutput::failure(&error, true, 1);
            }
            return RunCommandOutput {
                code: 1,
                stdout: String::new(),
                stderr: format!("Error: {error}\n"),
            };
        }
        Err(RunFailure::Execution(error)) => {
            return RunCommandOutput::failure(&error, json_output, 1)
        }
        Err(RunFailure::Interrupted) => {
            return RunCommandOutput::failure("interrupted", json_output, 130)
        }
    };
    let duration = start.elapsed().as_secs_f64();
    let p = events.projection;
    let summary = if options.quiet || options.json_output {
        String::new()
    } else {
        format!(
            "{}\n",
            summary_line(
                duration,
                p.model_calls,
                p.tool_calls,
                p.input_tokens,
                p.output_tokens,
                p.cache_read_tokens
            )
        )
    };
    let stdout = if options.full_json {
        let report = json!({
            "ok":true,"model":model,"workdir":workdir,
            "stats":{"duration_sec":duration_seconds(duration),"model_calls":p.model_calls,"tool_calls":p.tool_calls,
                "input_tokens":p.input_tokens-p.cache_read_tokens,"cache_read_tokens":p.cache_read_tokens,"output_tokens":p.output_tokens},
            "text":text,"responses":p.responses,"tools":p.tools,
        });
        format!("{}\n", json_dumps(&report, false))
    } else if options.quiet {
        String::new()
    } else if options.json_output {
        format!(
            "{}\n",
            json_dumps(
                &json!({"ok":true,"text":text,"model":model,"workdir":workdir}),
                false
            )
        )
    } else if text.ends_with('\n') {
        text
    } else {
        format!("{text}\n")
    };
    RunCommandOutput {
        code: 0,
        stdout,
        stderr: summary,
    }
}

use super::{
    bootstrap::{
        configure_headless_model, create_headless_run, HeadlessRunDependencies, HeadlessRunOptions,
    },
    server::{RunEvents, ServerError, ServerRun},
};
use crate::{
    application::{
        agent::{lifecycle_operations::partition_background_results, requests::AgentRunRequest},
        conversation::SharedApiSession,
        frontend::contracts::FrontendAgentRun,
    },
    core::{
        models::agent::{ModelSelection, TurnState, UserRequest},
        ports::{events::EventSink, frontend_settings::PermissionSettings},
    },
};
use std::sync::Arc;
use tokio::{runtime::Handle, sync::mpsc};

/// The resource lifetime seams of an already composed invocation.
pub type RuntimeOperation = Arc<dyn Fn() -> BoxFuture<'static, Result<(), String>> + Send + Sync>;

#[derive(Clone)]
pub struct HeadlessInvocation {
    pub services: HeadlessRunDependencies,
    pub selection: ModelSelection,
    pub permissions: Arc<dyn PermissionSettings>,
    pub api_session: Option<SharedApiSession>,
    pub open_runtime: RuntimeOperation,
    pub close_runtime: RuntimeOperation,
}

pub struct DeferredHeadlessInvocation<'a> {
    pub resolve: Box<dyn FnOnce() -> Result<HeadlessInvocation, String> + 'a>,
}

pub struct PreparedHeadless {
    invocation: HeadlessInvocation,
    mode: RunMode,
    allow_all: bool,
    server_workdir: Option<PathBuf>,
    state: InvocationState,
}

type Shutdown = Shared<BoxFuture<'static, Result<(), String>>>;

enum InvocationState {
    Ready,
    Started {
        owner: Handle,
        run: Option<Arc<dyn FrontendAgentRun>>,
    },
    Closing(Shutdown),
}

enum HeadlessEvent {
    Event(Box<AgentEvent>),
    Chunk(String),
}

struct ChannelEventSink(mpsc::UnboundedSender<HeadlessEvent>);

impl EventSink for ChannelEventSink {
    fn emit(&self, event: &AgentEvent) {
        // The CLI and HTTP projections consume only these two kinds. Keep
        // checkpoints, progress and transient model payloads out of the queue.
        if matches!(
            event,
            AgentEvent::ModelResponseReceived(_) | AgentEvent::ToolFinished(_)
        ) {
            let _ = self.0.send(HeadlessEvent::Event(Box::new(event.clone())));
        }
    }
}

enum HeadlessTarget<'a, 'b> {
    Cli(&'a mut HeadlessRunEvents<'b>),
    Http(&'a mut RunEvents<'b>),
}

impl HeadlessTarget<'_, '_> {
    async fn emit(&mut self, event: HeadlessEvent) -> Result<(), ServerError> {
        match (self, event) {
            (Self::Cli(target), HeadlessEvent::Event(event)) => {
                target.emit(&event);
                Ok(())
            }
            (Self::Cli(_), HeadlessEvent::Chunk(_)) => Ok(()),
            (Self::Http(target), HeadlessEvent::Event(event)) => target.emit(&event).await,
            (Self::Http(target), HeadlessEvent::Chunk(chunk)) => target.chunk(&chunk).await,
        }
    }
}

impl PreparedHeadless {
    pub fn from_cli(
        mut invocation: HeadlessInvocation,
        options: &RunOptions,
        key: &str,
    ) -> Result<Self, String> {
        invocation.selection = configure_headless_model(
            &invocation.services,
            &invocation.selection,
            options.api.as_deref(),
            options.base_url.as_deref(),
            options.model.as_deref(),
            key,
        )?;
        if options.allow_all {
            invocation
                .permissions
                .set_decision("*", "allow", "process")?;
        }
        if let Some(session) = invocation.api_session.as_ref() {
            let matches = {
                let session = session.lock();
                session.provider_id() == invocation.selection.provider_id
                    && session.model_id() == invocation.selection.model_id
            };
            if !matches {
                invocation.api_session = None;
            }
        }
        apply_request_settings(&invocation.services, options.effort, options.max_tokens);
        Ok(Self {
            invocation,
            mode: options.mode,
            allow_all: false,
            server_workdir: None,
            state: InvocationState::Ready,
        })
    }

    pub fn from_server(
        mut invocation: HeadlessInvocation,
        options: &super::server::ServeOptions,
    ) -> Result<Self, String> {
        invocation.selection = configure_headless_model(
            &invocation.services,
            &invocation.selection,
            options.api.as_deref(),
            options.base_url.as_deref(),
            options.model.as_deref(),
            &options.api_key,
        )?;
        apply_request_settings(&invocation.services, options.effort, options.max_tokens);
        invocation.api_session = None;
        Ok(Self {
            invocation,
            mode: RunMode::Agent,
            allow_all: options.allow_all,
            server_workdir: Some(options.workdir.clone()),
            state: InvocationState::Ready,
        })
    }

    async fn execute_owned(
        &mut self,
        prompt: &str,
        workdir: &Path,
        mut target: HeadlessTarget<'_, '_>,
    ) -> Result<String, ServerError> {
        if !matches!(self.state, InvocationState::Ready) {
            return Err(ServerError::Execution(
                "Headless invocation already used".into(),
            ));
        }
        // Take ownership before the first await: cancellation can happen
        // during startup, when there is a runtime but no agent run yet.
        let owner = Handle::try_current().map_err(|e| ServerError::Execution(e.to_string()))?;
        self.state = InvocationState::Started {
            owner: owner.clone(),
            run: None,
        };
        (self.invocation.open_runtime)()
            .await
            .map_err(ServerError::Execution)?;
        let (send, mut receive) = mpsc::unbounded_channel();
        let event_sink = Arc::new(ChannelEventSink(send.clone()));
        let mode = match self.mode {
            RunMode::Agent => "agent",
            RunMode::Swarm => "swarm",
        };
        let working = workdir.to_string_lossy();
        let run = create_headless_run(
            &self.invocation.services,
            HeadlessRunOptions {
                selection: self.invocation.selection.clone(),
                event_sink,
                permissions: self.invocation.permissions.clone(),
                workdir: &working,
                api_session: self.invocation.api_session.clone(),
                mode,
                allow_all: self.allow_all,
            },
        )
        .map_err(ServerError::Execution)?;
        self.state = InvocationState::Started {
            owner,
            run: Some(run.clone()),
        };
        // Keep the callback installed so provider streaming stays enabled,
        // but only an SSE client needs a copy of every individual text chunk.
        let stream_chunks =
            matches!(&target, HeadlessTarget::Http(events) if events.is_streaming());
        let on_chunk = Arc::new(move |s: &str| {
            if stream_chunks {
                let _ = send.send(HeadlessEvent::Chunk(s.into()));
            }
        });
        let execution = async {
            let mut request = AgentRunRequest {
                request: UserRequest {
                    text: prompt.into(),
                    ..Default::default()
                },
                on_chunk: Some(on_chunk.clone()),
                ..Default::default()
            };
            loop {
                let turn = run.execute(request).await.map_err(|e| e.to_string())?;
                if turn.state != TurnState::WAITING_BACKGROUND {
                    return Ok::<_, String>(turn.text);
                }

                let context = run.context();
                let background = context
                    .lock()
                    .background_manager
                    .clone()
                    .ok_or("Background manager not configured")?;
                let event = background
                    .get_finish_event()
                    .ok_or("Background completion loop not registered")?;
                request = loop {
                    background.clear_finish_event(true);
                    if !context.lock().has_running_subagents() {
                        let (notice, notifications) =
                            partition_background_results(background.drain(), &mut context.lock())?;
                        if !notice.is_empty() || !notifications.is_empty() {
                            break AgentRunRequest {
                                is_continuation: true,
                                background_resume: true,
                                user_initiated: false,
                                on_chunk: Some(on_chunk.clone()),
                                background_notifications: Some(notifications),
                                runtime_events: if notice.is_empty() {
                                    vec![]
                                } else {
                                    vec![notice]
                                },
                                ..Default::default()
                            };
                        }
                        if !background.running() {
                            return Ok(turn.text);
                        }
                    }
                    event.wait().await;
                };
            }
        };
        tokio::pin!(execution);
        let mut channel_open = true;
        let result = loop {
            tokio::select! {
                biased;
                next = receive.recv(), if channel_open => match next {
                    Some(event) => target.emit(event).await?,
                    None => channel_open = false,
                },
                result = &mut execution => break result,
            }
        };
        while let Ok(event) = receive.try_recv() {
            target.emit(event).await?;
        }
        result.map_err(ServerError::Execution)
    }

    fn begin_close(&mut self) -> Shutdown {
        let (owner, run) = match &mut self.state {
            InvocationState::Ready => (Handle::try_current().ok(), None),
            InvocationState::Started { owner, run } => (Some(owner.clone()), run.take()),
            InvocationState::Closing(shutdown) => return shutdown.clone(),
        };
        let close_runtime = self.invocation.close_runtime.clone();
        let cleanup = async move {
            let result = match run {
                Some(run) => std::panic::AssertUnwindSafe(async move { run.close().await })
                    .catch_unwind()
                    .await
                    .unwrap_or_else(|_| Err("Agent shutdown panicked".into())),
                None => Ok(()),
            };
            close_runtime().await.and(result)
        };
        let shutdown = match owner {
            Some(runtime) => {
                let task = runtime.spawn(cleanup);
                async move { task.await.map_err(|e| e.to_string())? }.boxed()
            }
            None => cleanup.boxed(),
        }
        .shared();
        self.state = InvocationState::Closing(shutdown.clone());
        shutdown
    }

    async fn close_owned(&mut self) -> Result<(), String> {
        self.begin_close().await
    }
}

impl Drop for PreparedHeadless {
    fn drop(&mut self) {
        if matches!(self.state, InvocationState::Started { .. }) {
            drop(self.begin_close());
        }
    }
}

fn apply_request_settings(
    services: &HeadlessRunDependencies,
    effort: Option<ReasoningEffort>,
    max_tokens: Option<u64>,
) {
    let mut overrides = services.settings_overrides.lock();
    if let Some(effort) = effort {
        overrides.insert("reasoning_effort".into(), effort.setting_value().into());
    }
    if let Some(max_tokens) = max_tokens {
        overrides.insert("max_tokens".into(), max_tokens.into());
    }
}

impl ReasoningEffort {
    pub fn setting_value(&self) -> &'static str {
        match self {
            Self::Default => "",
            Self::Low => "low",
            Self::Medium => "medium",
            Self::High => "high",
            Self::Xhigh => "xhigh",
            Self::Max => "max",
        }
    }
}

impl HeadlessRun for PreparedHeadless {
    fn model_id(&self) -> &str {
        &self.invocation.selection.model_id
    }
    fn execute<'a>(
        &'a mut self,
        prompt: &'a str,
        workdir: &'a Path,
        events: &'a mut HeadlessRunEvents<'_>,
    ) -> BoxFuture<'a, Result<String, String>> {
        Box::pin(async move {
            self.execute_owned(prompt, workdir, HeadlessTarget::Cli(events))
                .await
                .map_err(|e| e.to_string())
        })
    }
    fn close(&mut self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(self.close_owned())
    }
}

impl ServerRun for PreparedHeadless {
    fn model_id(&self) -> &str {
        &self.invocation.selection.model_id
    }
    fn execute<'a>(
        &'a mut self,
        prompt: &'a str,
        events: &'a mut RunEvents<'_>,
    ) -> BoxFuture<'a, Result<String, ServerError>> {
        Box::pin(async move {
            let workdir = self
                .server_workdir
                .clone()
                .ok_or_else(|| ServerError::Execution("Server workdir unavailable".into()))?;
            self.execute_owned(prompt, &workdir, HeadlessTarget::Http(events))
                .await
        })
    }
    fn close(&mut self) -> BoxFuture<'_, Result<(), ServerError>> {
        Box::pin(async move { self.close_owned().await.map_err(ServerError::Execution) })
    }
}

#[cfg(test)]
mod parity_tests {
    use super::*;
    #[test]
    fn headless_queue_preserves_projection_order_without_copying_transient_events() {
        use crate::core::models::agent_events::{
            ModelResponseReceived, ToolCheckpoint, ToolFinished, TurnCompleted,
        };
        let (sender, mut events) = mpsc::unbounded_channel();
        let sink = ChannelEventSink(sender);
        sink.emit(&ToolCheckpoint::default().into());
        sink.emit(&ModelResponseReceived::default().into());
        sink.emit(&ToolFinished::default().into());
        sink.emit(&TurnCompleted::default().into());
        assert_eq!(events.len(), 2);
        assert!(
            matches!(events.try_recv(), Ok(HeadlessEvent::Event(e)) if matches!(*e, AgentEvent::ModelResponseReceived(_)))
        );
        assert!(
            matches!(events.try_recv(), Ok(HeadlessEvent::Event(e)) if matches!(*e, AgentEvent::ToolFinished(_)))
        );
    }

    #[test]
    fn prompt_stripping_includes_ascii_information_separators() {
        assert_eq!(trim_whitespace("\u{1c}\u{1d} text\u{1e}\u{1f}"), "text");
        assert_eq!(trim_whitespace("\u{1c}\t\r \u{1d}"), "");
    }
    #[test]
    fn click_generation_limits_and_duration_precision() {
        assert_eq!(max_tokens("  +١_٠٠٠  "), Ok(1000));
        assert_eq!(
            max_tokens("-1").unwrap_err(),
            "-1 is not in the range x>=0."
        );
        assert_eq!(
            max_tokens("1.2").unwrap_err(),
            "'1.2' is not a valid integer range."
        );
        assert_eq!(command_timeout("  1e-2 "), Ok(0.01));
        assert_eq!(
            command_timeout("abc").unwrap_err(),
            "'abc' is not a valid float."
        );
        assert_eq!(duration_seconds(0.0005), 0.001);
        assert_eq!(duration_seconds(1.2345), 1.234);
    }
}
