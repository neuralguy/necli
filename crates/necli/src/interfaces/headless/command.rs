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
    #[arg(long, help = "Ignore redirected standard input")]
    pub no_stdin: bool,
    #[arg(skip)]
    pub(crate) control: RunControl,
    #[arg(
        long,
        allow_negative_numbers = true,
        value_parser = command_timeout,
        help = "Global timeout in seconds including stdin, 0 disables it"
    )]
    pub timeout: Option<f64>,
    #[arg(long, help = "Allow all tools without confirmation for this run")]
    pub allow_all: bool,
}

/// Match Click's IntRange and float coercion before entering the runtime.
pub(super) fn max_tokens(s: &str) -> Result<u64, String> {
    let n = parse_decimal_integer(s)
        .ok_or_else(|| format!("{} is not a valid integer range.", string_repr(s)))?;
    if n.as_i64().is_some_and(|value| value < 0) {
        return Err(format!("{n} is not in the range x>=0."));
    }
    n.as_u64()
        .filter(|value| i64::try_from(*value).is_ok())
        .ok_or_else(|| format!("{n} is not in the range 0<=x<={}.", i64::MAX))
}

fn command_timeout(s: &str) -> Result<f64, String> {
    let seconds =
        parse_float(s).ok_or_else(|| format!("{} is not a valid float.", string_repr(s)))?;
    if Duration::try_from_secs_f64(seconds)
        .ok()
        .and_then(|duration| Instant::now().checked_add(duration))
        .is_none()
    {
        return Err(format!(
            "{} is not a valid nonnegative timeout.",
            string_repr(s)
        ));
    }
    Ok(seconds)
}

/// Duration metadata follows round(seconds, 3), not a rounded intermediate
/// product: 0.0005, for instance, lies just above the binary halfway point.
pub(super) fn duration_seconds(value: f64) -> f64 {
    format!("{value:.3}").parse().unwrap_or(value)
}

use crate::interfaces::shared::formatting::{is_extended_whitespace, trim_whitespace};

impl RunOptions {
    pub fn full_prompt(&self, stdin_text: &str) -> Result<String, &'static str> {
        let mut full = self.prompt.join(" ");
        if trim_whitespace(&full).is_empty()
            && (self.no_stdin || trim_whitespace(stdin_text).is_empty())
        {
            return Err("empty prompt, pass it as an argument or through stdin");
        }
        if !self.no_stdin && !stdin_text.is_empty() {
            if !full.is_empty() {
                full.push_str("\n\n");
            }
            full.push_str("--- STDIN ---\n");
            full.push_str(stdin_text);
        }
        Ok(full)
    }

    pub(crate) fn resolve_api_key(&mut self) {
        if self
            .api_key
            .as_deref()
            .unwrap_or_default()
            .trim()
            .is_empty()
        {
            self.api_key = std::env::var("NECLI_API_KEY").ok();
        }
    }
}

use super::{
    presenter::{summary_line, tool_progress_line},
    projection::HeadlessProjection,
};
use crate::core::{
    json_parser::{parse_decimal_integer, parse_float},
    model_mapper::{json_dumps, string_repr, truthy, value_text},
    models::events::AgentEvent,
};
use futures::{
    future::{BoxFuture, Shared},
    FutureExt,
};
use serde_json::json;
use std::{
    io::{self, IsTerminal, Read, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant},
};

#[derive(Clone, Debug)]
pub struct RunCommandOutput {
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
}
impl RunCommandOutput {
    pub(crate) fn write(self) -> i32 {
        let mut stderr = io::stderr().lock();
        let mut stdout = io::stdout().lock();
        let diagnostics = stderr
            .write_all(self.stderr.as_bytes())
            .and_then(|_| stderr.flush());
        if let Err(error) = stdout
            .write_all(self.stdout.as_bytes())
            .and_then(|_| stdout.flush())
        {
            let _ = writeln!(stderr, "error: stdout: {error}");
            return 1;
        }
        if diagnostics.is_err() && self.code == 0 {
            return 1;
        }
        self.code
    }

    pub(crate) fn failure(error: &str, json_output: bool, code: i32) -> Self {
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

pub fn read_stdin_if_piped(no_stdin: bool) -> io::Result<String> {
    let stdin = io::stdin();
    if no_stdin || stdin.is_terminal() {
        return Ok(String::new());
    }
    let mut buffer = String::new();
    stdin.lock().read_to_string(&mut buffer)?;
    Ok(buffer)
}

async fn read_pipe() -> io::Result<String> {
    let (sender, receiver) = tokio::sync::oneshot::channel();
    std::thread::Builder::new()
        .name("run-stdin".into())
        .spawn(move || {
            let _ = sender.send(read_stdin_if_piped(false));
        })?;
    receiver.await.map_err(io::Error::other)?
}

#[derive(Clone, Debug, Default)]
pub(crate) struct RunControl {
    deadline: Option<Instant>,
    interrupted: Arc<AtomicBool>,
}

impl RunControl {
    pub(crate) fn cancelled(&self) -> bool {
        self.interrupted.load(Ordering::Acquire)
            || self.deadline.is_some_and(|at| Instant::now() >= at)
    }
}

async fn interruption() -> io::Result<i32> {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut terminate = signal(SignalKind::terminate())?;
        tokio::select! {
            _ = terminate.recv() => Ok(143),
            result = tokio::signal::ctrl_c() => result.map(|_| 130),
        }
    }
    #[cfg(not(unix))]
    tokio::signal::ctrl_c().await.map(|_| 130)
}

fn absolute_workdir(path: Option<&str>) -> Result<PathBuf, String> {
    let input = Path::new(path.unwrap_or("."));
    let directory = input.canonicalize().map_err(|error| match error.kind() {
        io::ErrorKind::NotFound => format!("workdir does not exist: {}", input.display()),
        _ => format!("cannot resolve workdir {}: {error}", input.display()),
    })?;
    if !directory.is_dir() {
        return Err(format!("workdir is not a directory: {}", input.display()));
    }
    if directory.to_str().is_none() {
        return Err("workdir must be valid UTF-8".into());
    }
    Ok(directory)
}

pub async fn run_command(
    mut options: RunOptions,
    stdin: &str,
    factory: impl FnOnce(&RunOptions, &str) -> Result<Box<dyn HeadlessRun>, String>,
    stderr: &mut (dyn FnMut(&str) + Send),
) -> RunCommandOutput {
    options.resolve_api_key();
    run_with_input(options, Some(stdin), factory, stderr).await
}

pub(crate) async fn run_with_input(
    mut options: RunOptions,
    stdin: Option<&str>,
    factory: impl FnOnce(&RunOptions, &str) -> Result<Box<dyn HeadlessRun>, String>,
    stderr: &mut (dyn FnMut(&str) + Send),
) -> RunCommandOutput {
    let start = Instant::now();
    let json_output = options.json_output || options.full_json;
    let usage_error = |error: &str| RunCommandOutput::failure(error, json_output, 2);
    let seconds = options.timeout.unwrap_or_default();
    let deadline = if seconds == 0.0 {
        None
    } else {
        let Some(at) = Duration::try_from_secs_f64(seconds)
            .ok()
            .and_then(|d| start.checked_add(d))
        else {
            return usage_error("invalid timeout");
        };
        Some(at)
    };
    options.control = RunControl {
        deadline,
        ..Default::default()
    };
    let interrupted = options.control.interrupted.clone();
    let mut listener = tokio::task::JoinSet::new();
    listener.spawn(async move {
        let code = interruption().await?;
        interrupted.store(true, Ordering::Release);
        Ok::<_, io::Error>(code)
    });
    let cancelled = async {
        let timer = async {
            match deadline {
                Some(at) => tokio::time::sleep_until(at.into()).await,
                None => std::future::pending().await,
            }
        };
        tokio::select! {
            Some(result) = listener.join_next() => match result {
                Ok(Ok(code)) => (code, "interrupted".to_owned()),
                Ok(Err(error)) => (1, error.to_string()),
                Err(error) => (1, error.to_string()),
            },
            _ = timer => (1, format!("timeout {}s exceeded", super::server::float_display(seconds))),
        }
    };
    tokio::pin!(cancelled);
    let input;
    let stdin = match stdin {
        Some(text) => text,
        None if options.no_stdin || io::stdin().is_terminal() => "",
        None => {
            input = tokio::select! {
                biased;
                (code, error) = &mut cancelled => return RunCommandOutput::failure(&error, json_output, code),
                result = read_pipe() => match result {
                    Ok(text) => text,
                    Err(error) => return usage_error(&format!("stdin: {error}")),
                },
            };
            &input
        }
    };
    let prompt = match options.full_prompt(stdin) {
        Ok(p) => p,
        Err(e) => return usage_error(e),
    };
    // Validate local inputs before allocating a runtime or applying transient
    // settings. Every successfully constructed run reaches close() below.
    let workdir = match absolute_workdir(options.workdir.as_deref()) {
        Ok(d) => d,
        Err(e) => return usage_error(&e),
    };
    let mut run = match factory(
        &options,
        options.api_key.as_deref().unwrap_or_default().trim(),
    ) {
        Ok(r) => r,
        Err(e) => return usage_error(&e),
    };
    let mut events = HeadlessRunEvents {
        quiet: options.quiet,
        projection: HeadlessProjection::new(options.full_json),
        output: stderr,
    };
    let model = run.model_id().to_owned();
    let result = tokio::select! {
        biased;
        error = &mut cancelled => Err(error),
        result = run.execute(&prompt, &workdir, &mut events), if !options.control.cancelled() => {
            if options.control.cancelled() {
                Err(cancelled.await)
            } else {
                result.map_err(|error| (1, error))
            }
        }
    };
    let close = run.close().await;
    let result = result.and_then(|text| close.map(|_| text).map_err(|error| (1, error)));
    let duration = start.elapsed().as_secs_f64();
    let p = events.projection;
    if options.full_json && (!options.quiet || result.is_err()) {
        let mut report = json!({
            "ok":result.is_ok(),"model":model,"workdir":workdir,
            "stats":{"duration_sec":duration_seconds(duration),"model_calls":p.model_calls,"tool_calls":p.tool_calls,
                "input_tokens":p.input_tokens-p.cache_read_tokens,"cache_read_tokens":p.cache_read_tokens,"output_tokens":p.output_tokens},
            "responses":p.responses,"tools":p.tools,
        });
        let code = match result {
            Ok(text) => {
                report["text"] = text.into();
                0
            }
            Err((code, error)) => {
                report["error"] = error.into();
                code
            }
        };
        return RunCommandOutput {
            code,
            stdout: format!("{}\n", json_dumps(&report, false)),
            stderr: String::new(),
        };
    }
    let text = match result {
        Ok(text) => text,
        Err((code, error)) => return RunCommandOutput::failure(&error, json_output, code),
    };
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
    let stdout = if options.quiet {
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

struct ChannelEventSink {
    sender: mpsc::UnboundedSender<HeadlessEvent>,
    cli: bool,
}

impl EventSink for ChannelEventSink {
    fn emit(&self, event: &AgentEvent) {
        let forward = match event {
            AgentEvent::ModelResponseReceived(_) | AgentEvent::ToolFinished(_) => true,
            AgentEvent::SubagentProgressEvent(progress) => {
                self.cli && matches!(progress.kind.as_str(), "usage" | "tool_finished")
            }
            AgentEvent::BackgroundJobEvent(event) => {
                self.cli && event.kind == "updated" && event.job.deliver_result
            }
            _ => false,
        };
        if forward {
            let _ = self
                .sender
                .send(HeadlessEvent::Event(Box::new(event.clone())));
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
        let event_sink = Arc::new(ChannelEventSink {
            sender: send.clone(),
            cli: matches!(target, HeadlessTarget::Cli(_)),
        });
        let mode = match self.mode {
            RunMode::Agent => "agent",
            RunMode::Swarm => "swarm",
        };
        let working = workdir
            .to_str()
            .ok_or_else(|| ServerError::Configuration("workdir must be valid UTF-8".into()))?;
        let run = create_headless_run(
            &self.invocation.services,
            HeadlessRunOptions {
                selection: self.invocation.selection.clone(),
                event_sink,
                permissions: self.invocation.permissions.clone(),
                workdir: working,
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
                if turn.interrupted || turn.state == TurnState::INTERRUPTED {
                    return Err("interrupted".into());
                }
                if turn.state == TurnState::FAILED {
                    return Err(if turn.text.is_empty() {
                        "turn failed".into()
                    } else {
                        turn.text
                    });
                }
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
        let sink = ChannelEventSink { sender, cli: true };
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
    fn headless_preserves_input_and_rejects_empty_requests() {
        use clap::Parser;
        let parsed = crate::cli::Cli::try_parse_from(["necli", "run", "\n  a "]).unwrap();
        let crate::cli::Command::Run(mut options) = parsed.command else {
            panic!()
        };
        assert_eq!(
            options.full_prompt("  b\n\n").unwrap(),
            "\n  a \n\n--- STDIN ---\n  b\n\n"
        );
        options.prompt.clear();
        assert_eq!(
            options.full_prompt("\n  b\n").unwrap(),
            "--- STDIN ---\n\n  b\n"
        );
        assert_eq!(
            options.full_prompt("\u{1c}\t\r \u{1d}"),
            Err("empty prompt, pass it as an argument or through stdin")
        );
    }

    #[test]
    fn headless_rejects_out_of_range_limits() {
        for input in ["-1", "inf", "NaN", "1e80"] {
            assert!(command_timeout(input).is_err());
        }
        assert_eq!(command_timeout("0"), Ok(0.0));
        assert_eq!(max_tokens("9223372036854775807"), Ok(i64::MAX as u64));
        assert!(max_tokens("9223372036854775808").is_err());
        assert!(max_tokens("18446744073709551616").is_err());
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
