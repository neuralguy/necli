//! Each server task owns its entire MCP session. A synchronous caller submits
//! one message at a time; abandoned queued work cannot reach the server.
use crate::{
    core::{
        model_mapper::{value_text, truthy},
        models::{
            mode::AgentMode,
            permission::{PermissionRequest, RiskAssessment},
            primitives::JsonMap,
            tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
        },
        ports::tools::DynamicToolSource,
    },
    infrastructure::{
        configuration::{logger::logger, mcp::validate_server},
        tools::{
            mcp_search::MCPToolRegistration,
            runtime::catalog::{RegisteredTool, ToolHandler, ToolRegistry},
        },
    },
};
use indexmap::IndexMap;
use parking_lot::{Mutex, RwLock};
use serde_json::{json, Value};
use std::{
    future::Future,
    process::Stdio,
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc as std_mpsc, Arc,
    },
    thread,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines},
    process::{Child, ChildStdin, ChildStdout, Command},
    runtime::Handle,
    sync::{mpsc, oneshot, watch},
    task::JoinHandle,
};
pub const MCP_TOOL_PREFIX: &str = "mcp__";
const STARTUP_CANCELLED: &str = "MCP initialization cancelled";

fn startup_closed(closed: Option<&watch::Receiver<bool>>) -> bool {
    closed.is_some_and(|signal| *signal.borrow() || signal.has_changed().is_err())
}

pub fn _make_tool_name(server_id: &str, tool_name: &str) -> String {
    format!("{MCP_TOOL_PREFIX}{server_id}__{tool_name}")
}
pub fn _parse_tool_name(full: &str) -> Option<(&str, &str)> {
    let (sid, name) = full.strip_prefix(MCP_TOOL_PREFIX)?.split_once("__")?;
    (!sid.is_empty() && !name.is_empty()).then_some((sid, name))
}
#[derive(Clone, Debug, Default)]
pub struct MCPTool {
    pub server_id: String,
    pub name: String,
    pub full_name: String,
    pub description: String,
    pub input_schema: JsonMap,
}
#[derive(Clone, Debug)]
pub struct MCPServer {
    pub id: String,
    pub config: JsonMap,
    pub tools: Vec<MCPTool>,
    pub description: String,
    pub status: String,
    pub error: String,
    pub session: Option<Arc<ServerTask>>,
}
impl Default for MCPServer {
    fn default() -> Self {
        Self {
            id: String::new(),
            config: Default::default(),
            tools: vec![],
            description: String::new(),
            status: "disconnected".into(),
            error: String::new(),
            session: None,
        }
    }
}
impl MCPServer {
    pub fn new(id: impl Into<String>, config: JsonMap) -> Self {
        Self {
            id: id.into(),
            config,
            ..Default::default()
        }
    }
}
struct LoopThread {
    runtime: Handle,
    stop: oneshot::Sender<()>,
    thread: thread::JoinHandle<()>,
}
pub(super) struct RuntimeLoop {
    name: &'static str,
    owner: Mutex<Option<LoopThread>>,
}
impl RuntimeLoop {
    pub fn new(name: &'static str) -> Self {
        Self {
            name,
            owner: Mutex::new(None),
        }
    }
    pub fn _ensure_loop(&self) -> Result<Handle, String> {
        let mut slot = self.owner.lock();
        if let Some(owner) = slot.as_ref() {
            if !owner.thread.is_finished() {
                return Ok(owner.runtime.clone());
            }
        }
        let (stop, shutdown) = oneshot::channel();
        let (ready, rx) = std_mpsc::sync_channel(1);
        let thread = thread::Builder::new()
            .name(self.name.to_lowercase() + "-loop")
            .spawn(move || {
                match tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                {
                    Ok(runtime) => {
                        let _ = ready.send(Ok(runtime.handle().clone()));
                        let _ = runtime.block_on(shutdown);
                        runtime.shutdown_timeout(Duration::from_secs(5));
                    }
                    Err(e) => {
                        let _ = ready.send(Err(e.to_string()));
                    }
                }
            })
            .map_err(|e| e.to_string())?;
        let runtime = rx
            .recv_timeout(Duration::from_secs(5))
            .map_err(|_| format!("{} loop failed to start", self.name))??;
        *slot = Some(LoopThread {
            runtime: runtime.clone(),
            stop,
            thread,
        });
        Ok(runtime)
    }
    pub fn _submit<T: Send + 'static>(
        &self,
        future: impl Future<Output = Result<T, String>> + Send + 'static,
        timeout: f64,
    ) -> Result<T, String> {
        let runtime = self._ensure_loop()?;
        let (tx, rx) = std_mpsc::sync_channel(1);
        let task = runtime.spawn(async move {
            let _ = tx.send(future.await);
        });
        let duration = Duration::try_from_secs_f64(timeout.max(0.0)).unwrap_or(Duration::MAX);
        match rx.recv_timeout(duration) {
            Ok(result) => result,
            Err(std_mpsc::RecvTimeoutError::Timeout) => {
                task.abort();
                Err("TimeoutError: ".into())
            }
            Err(_) => Err(format!("{} loop stopped", self.name)),
        }
    }
    pub fn stop(&self) {
        let Some(owner) = self.owner.lock().take() else {
            return;
        };
        let _ = owner.stop.send(());
        if owner.thread.thread().id() != thread::current().id() {
            let _ = owner.thread.join();
        }
    }
}
impl Drop for RuntimeLoop {
    fn drop(&mut self) {
        self.stop();
    }
}

#[derive(Debug)]
struct Call {
    name: String,
    args: JsonMap,
    expired: Arc<AtomicBool>,
    deadline: Option<Instant>,
    reply: std_mpsc::SyncSender<Result<(String, bool), String>>,
}
#[derive(Debug)]
pub struct ServerTask {
    queue: mpsc::UnboundedSender<Call>,
    close: watch::Sender<bool>,
    task: Mutex<Option<JoinHandle<()>>>,
}

struct Http {
    client: reqwest::Client,
    url: String,
    session: Option<String>,
    protocol: Option<String>,
    needs_handshake: bool,
}
impl Http {
    fn request(&self, method: reqwest::Method) -> reqwest::RequestBuilder {
        let mut request = self.client.request(method, &self.url).header(
            reqwest::header::ACCEPT,
            "application/json, text/event-stream",
        );
        if let Some(id) = &self.session {
            request = request.header("Mcp-Session-Id", id)
        }
        if let Some(protocol) = &self.protocol {
            request = request.header("MCP-Protocol-Version", protocol)
        }
        request
    }
    async fn post(&mut self, msg: &Value) -> Result<Value, String> {
        let mut response = self
            .request(reqwest::Method::POST)
            .json(msg)
            .send()
            .await
            .map_err(|e| e.to_string())?;
        if response.status() == reqwest::StatusCode::NOT_FOUND && self.session.take().is_some() {
            self.needs_handshake = true;
        }
        response.error_for_status_ref().map_err(|e| e.to_string())?;
        if let Some(id) = response
            .headers()
            .get("mcp-session-id")
            .and_then(|v| v.to_str().ok())
        {
            self.session = Some(id.to_string());
        }
        let Some(id) = msg.get("id") else {
            return Ok(Value::Null);
        };
        if !response
            .headers()
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .is_some_and(|s| s.starts_with("text/event-stream"))
        {
            let payload = response.json::<Value>().await.map_err(|e| e.to_string())?;
            if payload["id"] != *id {
                return Err("MCP response ID mismatch".into());
            }
            return Ok(payload);
        }
        let mut pending = Vec::new();
        let mut data = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(|e| e.to_string())? {
            pending.extend_from_slice(&chunk);
            let mut start = 0;
            while let Some(n) = pending[start..].iter().position(|b| *b == b'\n') {
                let line = &pending[start..start + n];
                let line = line.strip_suffix(b"\r").unwrap_or(line);
                start += n + 1;
                if line.is_empty() {
                    if data.is_empty() {
                        continue;
                    }
                    let payload: Value =
                        serde_json::from_slice(&data).map_err(|e| e.to_string())?;
                    data.clear();
                    if payload["id"] == *id && payload.get("method").is_none() {
                        return Ok(payload);
                    }
                    if let Some(reply) = server_reply(&payload) {
                        self.request(reqwest::Method::POST)
                            .json(&reply)
                            .send()
                            .await
                            .map_err(|e| e.to_string())?;
                    }
                } else if let Some(bytes) = line.strip_prefix(b"data:") {
                    if !data.is_empty() {
                        data.push(b'\n');
                    }
                    data.extend_from_slice(bytes.strip_prefix(b" ").unwrap_or(bytes));
                }
            }
            pending.drain(..start);
        }
        Err("MCP HTTP event stream closed before response".into())
    }
}
fn server_reply(msg: &Value) -> Option<Value> {
    let id = msg.get("id")?;
    Some(if msg.get("method")?.as_str() == Some("ping") {
        json!({"jsonrpc":"2.0","id":id,"result":{}})
    } else {
        json!({"jsonrpc":"2.0","id":id,"error":{"code":-32601,"message":"Method not found"}})
    })
}
struct Pipes {
    child: Child,
    stdin: ChildStdin,
    stdout: Lines<BufReader<ChildStdout>>,
}
impl Pipes {
    async fn write(&mut self, msg: &Value) -> Result<(), String> {
        let mut data = serde_json::to_vec(msg).map_err(|e| e.to_string())?;
        data.push(b'\n');
        self.stdin
            .write_all(&data)
            .await
            .map_err(|e| e.to_string())?;
        self.stdin.flush().await.map_err(|e| e.to_string())
    }
    async fn post(&mut self, msg: &Value) -> Result<Value, String> {
        self.write(msg).await?;
        let Some(id) = msg.get("id") else {
            return Ok(Value::Null);
        };
        while let Some(line) = self.stdout.next_line().await.map_err(|e| e.to_string())? {
            let Ok(payload) = serde_json::from_str::<Value>(&line) else {
                continue;
            };
            if let Some(reply) = server_reply(&payload) {
                self.write(&reply).await?;
                continue;
            }
            if payload["id"] == *id {
                return Ok(payload);
            }
        }
        Err("ConnectionError: MCP child closed its stdout".into())
    }
}
enum Transport {
    Stdio(Box<Pipes>),
    Http(Http),
}
struct Session {
    transport: Transport,
    serial: u64,
}
impl Session {
    fn new(cfg: &JsonMap) -> Result<Self, String> {
        let transport = if cfg.get("transport").and_then(Value::as_str) == Some("http") {
            let mut headers = reqwest::header::HeaderMap::new();
            if let Some(values) = cfg.get("headers").and_then(Value::as_object) {
                for (name, value) in values {
                    let name = reqwest::header::HeaderName::from_bytes(name.as_bytes())
                        .map_err(|e| e.to_string())?;
                    let value = reqwest::header::HeaderValue::from_str(
                        value.as_str().ok_or("Header value must be a string")?,
                    )
                    .map_err(|e| e.to_string())?;
                    headers.insert(name, value);
                }
            }
            let client = reqwest::Client::builder()
                .default_headers(headers)
                .build()
                .map_err(|e| e.to_string())?;
            Transport::Http(Http {
                client,
                url: cfg["url"].as_str().ok_or("Missing URL")?.into(),
                session: None,
                protocol: None,
                needs_handshake: true,
            })
        } else {
            let command = cfg["command"]
                .as_str()
                .ok_or("MCP command must be a string")?;
            let mut proc = Command::new(command);
            for arg in cfg
                .get("args")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
            {
                proc.arg(arg.as_str().ok_or("MCP argument must be a string")?);
            }
            // Match the SDK's restricted stdio environment plus configured overrides.
            let inherited: &[&str] = if cfg!(windows) {
                &[
                    "APPDATA",
                    "HOMEDRIVE",
                    "HOMEPATH",
                    "LOCALAPPDATA",
                    "PATH",
                    "PATHEXT",
                    "PROCESSOR_ARCHITECTURE",
                    "SYSTEMDRIVE",
                    "SYSTEMROOT",
                    "TEMP",
                    "USERNAME",
                    "USERPROFILE",
                    "PROGRAMFILES",
                    "PROGRAMFILES(X86)",
                ]
            } else {
                &["HOME", "LOGNAME", "PATH", "SHELL", "TERM", "USER"]
            };
            proc.env_clear();
            for key in inherited {
                if let Ok(value) = std::env::var(key) {
                    if !value.starts_with("()") {
                        proc.env(key, value);
                    }
                }
            }
            if let Some(env) = cfg.get("env").and_then(Value::as_object) {
                for (key, value) in env {
                    proc.env(
                        key,
                        value
                            .as_str()
                            .ok_or("MCP environment values must be strings")?,
                    );
                }
            }
            let mut child = proc
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .kill_on_drop(true)
                .spawn()
                .map_err(|e| e.to_string())?;
            let stdin = child.stdin.take().ok_or("Missing MCP stdin")?;
            let stdout = BufReader::new(child.stdout.take().ok_or("Missing MCP stdout")?).lines();
            Transport::Stdio(Box::new(Pipes {
                child,
                stdin,
                stdout,
            }))
        };
        Ok(Self {
            transport,
            serial: 0,
        })
    }
    async fn post(&mut self, msg: &Value) -> Result<Value, String> {
        let payload = match &mut self.transport {
            Transport::Stdio(client) => client.post(msg).await?,
            Transport::Http(client) => client.post(msg).await?,
        };
        if let Some(error) = payload.get("error") {
            return Err(error
                .get("message")
                .map(value_text)
                .unwrap_or_else(|| value_text(error)));
        }
        Ok(payload.get("result").cloned().unwrap_or(Value::Null))
    }
    fn request(&mut self, method: &str, params: Value) -> Value {
        self.serial += 1;
        json!({"jsonrpc":"2.0","id":self.serial,"method":method,"params":params})
    }
    async fn handshake(&mut self) -> Result<String, String> {
        if let Transport::Http(client) = &mut self.transport {
            client.session = None;
            client.protocol = None;
        }
        let request = self.request(
            "initialize",
            json!({
                "protocolVersion":"2025-03-26","capabilities":{},
                "clientInfo":{"name":"necli","version":env!("CARGO_PKG_VERSION")}
            }),
        );
        let initialized = self.post(&request).await?;
        if let Transport::Http(client) = &mut self.transport {
            client.protocol = initialized["protocolVersion"].as_str().map(str::to_string);
        }
        let description = initialized["serverInfo"]["description"]
            .as_str()
            .unwrap_or_default()
            .into();
        self.post(&json!({"jsonrpc":"2.0","method":"notifications/initialized"}))
            .await?;
        if let Transport::Http(client) = &mut self.transport {
            client.needs_handshake = false;
        }
        Ok(description)
    }
    fn needs_handshake(&self) -> bool {
        matches!(&self.transport, Transport::Http(client) if client.needs_handshake)
    }
    async fn rpc(
        &mut self,
        method: &str,
        params: Value,
        deadline: Option<Instant>,
    ) -> Result<Value, String> {
        let request = self.request(method, params);
        if !self.needs_handshake() {
            let result = self.post(&request).await;
            if !self.needs_handshake() {
                return result;
            }
        }

        if let Some(deadline) = deadline {
            tokio::time::timeout_at(deadline.into(), self.handshake())
                .await
                .map_err(|_| "TimeoutError: ")??;
            if Instant::now() >= deadline {
                return Err("TimeoutError: ".into());
            }
        } else {
            self.handshake().await?;
        }
        self.post(&request).await
    }
    async fn initialize(&mut self, id: &str) -> Result<(String, Vec<MCPTool>), String> {
        let description = self.handshake().await?;
        let response = self.rpc("tools/list", json!({}), None).await?;
        let mut tools = vec![];
        for item in response["tools"]
            .as_array()
            .ok_or("MCP tools/list did not return tools")?
        {
            let name = item["name"].as_str().ok_or("Missing MCP tool name")?;
            tools.push(MCPTool {
                server_id: id.to_string(),
                name: name.into(),
                full_name: _make_tool_name(id, name),
                description: item["description"].as_str().unwrap_or_default().into(),
                input_schema: item["inputSchema"].as_object().cloned().unwrap_or_default(),
            });
        }
        Ok((description, tools))
    }
    async fn close(self) {
        match self.transport {
            Transport::Stdio(pipes) => {
                let Pipes {
                    mut child,
                    mut stdin,
                    stdout,
                } = *pipes;
                let _ = stdin.shutdown().await;
                drop(stdin);
                // Keep the read side open while a server writes its shutdown footer.
                let _stdout = stdout;
                if tokio::time::timeout(Duration::from_secs(2), child.wait())
                    .await
                    .is_err()
                {
                    let _ = child.kill().await;
                }
            }
            Transport::Http(http) => {
                if http.session.is_some() {
                    let _ = http.request(reqwest::Method::DELETE).send().await;
                }
            }
        }
    }
}

pub(super) async fn call_http_tool(
    url: &str,
    headers: Value,
    name: &str,
    arguments: Value,
) -> Result<Value, String> {
    let config = json!({"transport":"http", "url":url, "headers":headers});
    let mut session = Session::new(config.as_object().unwrap())?;
    session.handshake().await?;
    let result = session
        .rpc(
            "tools/call",
            json!({"name":name,"arguments":arguments}),
            None,
        )
        .await;
    session.close().await;
    result
}

#[derive(Clone)]
pub struct MCPManager {
    pub servers: Arc<RwLock<IndexMap<String, MCPServer>>>,
    runtime: Arc<RuntimeLoop>,
    connection_lock: Arc<Mutex<()>>,
    startup_close: Option<watch::Receiver<bool>>,
}
impl Default for MCPManager {
    fn default() -> Self {
        Self::new()
    }
}
impl MCPManager {
    pub fn new() -> Self {
        Self {
            servers: Default::default(),
            runtime: Arc::new(RuntimeLoop::new("MCP")),
            connection_lock: Default::default(),
            startup_close: None,
        }
    }
    pub(crate) fn with_startup_close(mut self, closed: watch::Receiver<bool>) -> Self {
        self.startup_close = Some(closed);
        self
    }

    pub fn connect_all(&self, configs: &[JsonMap]) {
        for cfg in configs {
            if startup_closed(self.startup_close.as_ref()) {
                break;
            }
            if !cfg.get("enabled").is_none_or(truthy) || !cfg.get("id").is_some_and(truthy) {
                continue;
            }
            if let Err(e) = self.connect(cfg) {
                logger.warning(&format!("mcp connect '{}' failed: {e}", value_text(&cfg["id"])));
            }
        }
    }
    pub fn connect(&self, cfg: &JsonMap) -> Result<MCPServer, String> {
        let id = cfg
            .get("id")
            .and_then(Value::as_str)
            .ok_or("MCP server config missing 'id'")?;
        let _guard = self.connection_lock.lock();
        let mut server = MCPServer::new(id, cfg.clone());
        let stale = {
            let mut servers = self.servers.write();
            if let Some(existing) = servers.get(id).filter(|s| s.status == "connected") {
                return Ok(existing.clone());
            }
            servers.insert(id.into(), server.clone())
        };
        if let Some(previous) = stale.and_then(|s| s.session) {
            self._disconnect_async(id, previous);
        }
        match self._connect_async(&mut server) {
            Ok(()) => {
                server.status = "connected".into();
                logger.info(&format!(
                    "mcp connected: {id} ({} tools)",
                    server.tools.len()
                ));
            }
            Err(error)
                if error == STARTUP_CANCELLED && startup_closed(self.startup_close.as_ref()) =>
            {
                server.status = "disconnected".into();
            }
            Err(error) => {
                server.status = "error".into();
                server.error = error;
                logger.warning(&format!("mcp connect '{id}' error: {}", server.error));
            }
        }
        self.servers.write().insert(id.into(), server.clone());
        Ok(server)
    }

    fn _connect_async(&self, server: &mut MCPServer) -> Result<(), String> {
        if startup_closed(self.startup_close.as_ref()) {
            return Err(STARTUP_CANCELLED.into());
        }
        validate_server(&server.config)?;
        let runtime = self.runtime._ensure_loop()?;
        let (ready, rx) = std_mpsc::sync_channel(1);
        let (queue, commands) = mpsc::unbounded_channel();
        let (close, signal) = watch::channel(false);
        let task = runtime.spawn(Self::_server_task(
            server.clone(),
            ready,
            commands,
            signal,
            self.startup_close.clone(),
        ));
        let (description, tools) = match rx.recv_timeout(Duration::from_secs(30)) {
            Ok(ready) => ready?,
            Err(e) => {
                task.abort();
                return Err(match e {
                    std_mpsc::RecvTimeoutError::Timeout => "TimeoutError: ".to_string(),
                    _ => "MCP server disconnected during initialization".to_string(),
                });
            }
        };
        server.description = description;
        server.tools = tools;
        server.session = Some(Arc::new(ServerTask {
            queue,
            close,
            task: Mutex::new(Some(task)),
        }));
        Ok(())
    }

    async fn _server_task(
        server: MCPServer,
        ready: std_mpsc::SyncSender<Result<(String, Vec<MCPTool>), String>>,
        mut commands: mpsc::UnboundedReceiver<Call>,
        mut closed: watch::Receiver<bool>,
        startup_close: Option<watch::Receiver<bool>>,
    ) {
        if startup_closed(startup_close.as_ref()) {
            let _ = ready.send(Err(STARTUP_CANCELLED.into()));
            return;
        }
        let mut session = match Session::new(&server.config) {
            Ok(session) => session,
            Err(e) => {
                let _ = ready.send(Err(e));
                return;
            }
        };
        let result = if let Some(mut startup_close) = startup_close {
            tokio::select! {
                biased;
                _ = startup_close.wait_for(|closed| *closed) => {
                    // Unblock the initialization caller immediately. Dropping
                    // Session cancels HTTP I/O and kills an uninitialized stdio
                    // child. Established sessions still use normal shutdown.
                    let _ = ready.send(Err(STARTUP_CANCELLED.into()));
                    return;
                },
                result = session.initialize(&server.id) => result,
            }
        } else {
            session.initialize(&server.id).await
        };
        let failed = result.is_err();
        if ready.send(result).is_err() || failed {
            session.close().await;
            return;
        }
        while !*closed.borrow() {
            let call = tokio::select! {
                biased;
                _=closed.changed()=>break,
                next=commands.recv()=>match next{Some(next)=>next,None=>break},
            };
            if call.expired.load(Ordering::Acquire)
                || call.deadline.is_some_and(|at| Instant::now() >= at)
            {
                let _ = call.reply.send(Err("TimeoutError: ".into()));
                continue;
            }
            if *closed.borrow() {
                let _ = call
                    .reply
                    .send(Err("RuntimeError: MCP server is disconnecting".into()));
                continue;
            }
            let answer = Self::_do_call_tool(&mut session, &call).await;
            if !call.expired.load(Ordering::Acquire) {
                let _ = call.reply.send(answer);
            }
        }
        commands.close();
        while let Ok(call) = commands.try_recv() {
            let _ = call.reply.send(Err(
                "RuntimeError: MCP server disconnected before tool call".into(),
            ));
        }
        session.close().await;
    }

    pub fn disconnect(&self, server_id: &str) {
        let _guard = self.connection_lock.lock();
        let task = self
            .servers
            .read()
            .get(server_id)
            .and_then(|s| s.session.clone());
        if let Some(task) = task {
            self._disconnect_async(server_id, task);
        }
        if let Some(server) = self.servers.write().get_mut(server_id) {
            server.status = "disconnected".into();
            server.tools.clear();
            server.session = None;
        }
    }
    fn _disconnect_async(&self, server_id: &str, session: Arc<ServerTask>) {
        let _ = session.close.send(true);
        let Some(mut task) = session.task.lock().take() else {
            return;
        };
        let id = server_id.to_string();
        let result = self.runtime._submit(
            async move {
                if tokio::time::timeout(Duration::from_secs(8), &mut task)
                    .await
                    .is_err()
                {
                    logger.warning(&format!("mcp server task '{id}' did not exit in time"));
                    task.abort();
                    let _ = task.await;
                }
                Ok(())
            },
            10.0,
        );
        if let Err(e) = result {
            logger.warning(&format!("mcp disconnect '{server_id}' error: {e}"));
        }
    }
    pub fn shutdown(&self) {
        let ids = self.servers.read().keys().cloned().collect::<Vec<_>>();
        for id in ids {
            self.disconnect(&id);
        }
        self.runtime.stop();
    }

    pub fn call_tool(&self, full_name: &str, args: &JsonMap, timeout: f64) -> ToolResult {
        let error = |output: String| ToolResult {
            name: full_name.into(),
            status: "error".into(),
            output,
            exit_code: 1,
            command: full_name.into(),
            ..Default::default()
        };
        let Some((sid, name)) = _parse_tool_name(full_name) else {
            return error(format!("invalid MCP tool name: {full_name}"));
        };
        let server = self.servers.read().get(sid).cloned();
        if server.as_ref().is_none_or(|s| s.status != "connected") {
            let status = server.as_ref().map_or("missing", |s| &s.status);
            return error(format!(
                "MCP server '{sid}' not connected (status={status})"
            ));
        }
        match self._call_tool_async(&server.unwrap(), name, args, timeout) {
            Ok((output, is_error)) => ToolResult {
                name: full_name.into(),
                status: if is_error { "error" } else { "ok" }.into(),
                output,
                exit_code: i64::from(is_error),
                command: format!("{sid}.{name}"),
                ..Default::default()
            },
            Err(e) => {
                logger.warning(&format!("mcp call '{full_name}' failed: {e}"));
                let reason = if e.contains("Error: ") {
                    e
                } else {
                    format!("RuntimeError: {e}")
                };
                error(format!("MCP call failed: {reason}"))
            }
        }
    }
    fn _call_tool_async(
        &self,
        server: &MCPServer,
        name: &str,
        args: &JsonMap,
        timeout: f64,
    ) -> Result<(String, bool), String> {
        let session = server
            .session
            .as_ref()
            .filter(|s| s.task.lock().as_ref().is_some_and(|t| !t.is_finished()))
            .ok_or_else(|| format!("MCP server '{}' is not running", server.id))?;
        let (reply, rx) = std_mpsc::sync_channel(1);
        let expired = Arc::new(AtomicBool::new(false));
        let duration = Duration::try_from_secs_f64(timeout.max(0.0)).unwrap_or(Duration::MAX);
        let deadline = Instant::now().checked_add(duration);
        session
            .queue
            .send(Call {
                name: name.into(),
                args: args.clone(),
                expired: expired.clone(),
                deadline,
                reply,
            })
            .map_err(|_| "MCP server disconnected before tool call".to_string())?;
        match rx.recv_timeout(duration) {
            Ok(result) => result,
            Err(std_mpsc::RecvTimeoutError::Timeout) => {
                expired.store(true, Ordering::Release);
                Err("TimeoutError: ".into())
            }
            Err(_) => Err("MCP server disconnected during tool call".into()),
        }
    }
    async fn _do_call_tool(session: &mut Session, call: &Call) -> Result<(String, bool), String> {
        let result = session
            .rpc(
                "tools/call",
                json!({"name":call.name,"arguments":call.args}),
                call.deadline,
            )
            .await?;
        Ok(Self::tool_content(&result))
    }
    pub fn tool_content(result: &Value) -> (String, bool) {
        let mut parts = vec![];
        for item in result["content"].as_array().into_iter().flatten() {
            parts.push(match item["type"].as_str() {
                Some("text") => item["text"].as_str().unwrap_or_default().into(),
                Some("image") => {
                    let mime = item["mimeType"]
                        .as_str()
                        .or_else(|| item["mime_type"].as_str())
                        .unwrap_or_default();
                    let n = item["data"].as_str().unwrap_or_default().chars().count();
                    format!("[image/{mime} returned, {n} b64 chars]")
                }
                Some("resource") => format!(
                    "[resource: {}]",
                    item["resource"]["uri"].as_str().unwrap_or("?")
                ),
                _ => value_text(item),
            })
        }
        let text = parts.join("\n").trim().to_string();
        if result["isError"] == true || result["is_error"] == true {
            (format!("[MCP tool error]\n{text}"), true)
        } else if text.is_empty() {
            ("[empty result]".into(), false)
        } else {
            (text, false)
        }
    }
    pub fn list_tools(&self) -> Vec<MCPTool> {
        self.servers
            .read()
            .values()
            .filter(|s| s.status == "connected")
            .flat_map(|s| s.tools.clone())
            .collect()
    }
    pub fn list_servers_info(&self) -> Vec<JsonMap> {
        self.servers
            .read()
            .values()
            .map(|s| {
                json!({
                    "id":s.id,"status":s.status,"error":s.error,"tool_count":s.tools.len(),
                    "tools":s.tools.iter().map(|tool|&tool.name).collect::<Vec<_>>(),
                    "command":s.config.get("command").cloned().unwrap_or_else(||"".into())
                })
                .as_object()
                .unwrap()
                .clone()
            })
            .collect()
    }
    pub fn connected(&self) -> i64 {
        self.servers
            .read()
            .values()
            .filter(|s| s.status == "connected")
            .count() as i64
    }
}

pub fn init_mcp_from_config(manager: &MCPManager, configs: &[JsonMap]) -> i64 {
    manager.connect_all(configs);
    manager.connected()
}
pub fn register_mcp_tools(manager: &MCPManager, registry: &dyn DynamicToolSource<RegisteredTool>) {
    for item in manager.list_tools() {
        let Some(server) = manager.servers.read().get(&item.server_id).cloned() else {
            continue;
        };
        let handler = _make_handler(manager, &item.full_name);
        let descriptor = ToolDescriptor {
            name: item.full_name,
            description: item.description,
            input_schema: if item.input_schema.is_empty() {
                json!({"type":"object","properties":{}})
                    .as_object()
                    .unwrap()
                    .clone()
            } else {
                item.input_schema
            },
            policy: ToolPolicy {
                allowed_modes: [AgentMode::AGENT, AgentMode::SWARM].into(),
                scheduling: "serial".into(),
                stream_phase: "inline".into(),
                allowed_roles: ["implement".to_string()].into(),
                ..Default::default()
            },
            category: "mcp".into(),
            ..Default::default()
        };
        let mut tool = RegisteredTool::new(descriptor, handler, |call| PermissionRequest {
            risk: RiskAssessment {
                level: "unknown".into(),
                ..Default::default()
            },
            operation: call.tool_name.clone(),
            parameters: call.args.clone(),
            ..Default::default()
        });
        tool.strict_schema = false;
        let servers = manager.servers.clone();
        let id = server.id.clone();
        tool.available = Some(Arc::new(move || {
            servers
                .read()
                .get(&id)
                .is_some_and(|s| s.status == "connected")
        }));
        tool.requires_unrestricted_filesystem = true;
        registry.register(
            MCPToolRegistration {
                tool,
                server_id: server.id,
                server_description: server.description,
            }
            .into(),
        );
    }
}
fn _make_handler(manager: &MCPManager, full_name: &str) -> ToolHandler {
    let manager = manager.clone();
    let name = full_name.to_string();
    ToolHandler::plain(move |call: &ToolCall| manager.call_tool(&name, &call.args, 120.0))
}
pub fn reconnect_mcp(manager: &MCPManager, registry: &ToolRegistry, configs: &[JsonMap]) -> i64 {
    for name in registry.names() {
        if name.starts_with(MCP_TOOL_PREFIX) {
            registry.unregister(&name);
        }
    }
    manager.shutdown();
    let connected = init_mcp_from_config(manager, configs);
    register_mcp_tools(manager, registry);
    connected
}
impl RuntimeLoop {
    pub fn running(&self) -> bool {
        self.owner
            .lock()
            .as_ref()
            .is_some_and(|owner| !owner.thread.is_finished())
    }
}

#[cfg(all(test, unix))]
mod startup_tests {
    use super::*;

    #[tokio::test]
    async fn terminal_close_releases_hung_initialization_and_skips_later_servers() {
        let dir = tempfile::tempdir().unwrap();
        let marker = dir.path().join("initializing");
        let configs = [
            json!({
                "id": "stalled",
                "command": "/bin/sh",
                "args": ["-c", "read -r request; : > \"$1\"; exec sleep 120", "fixture", marker],
            })
            .as_object()
            .unwrap()
            .clone(),
            json!({"id": "later", "command": "/bin/false"})
                .as_object()
                .unwrap()
                .clone(),
        ];
        let (close, receiver) = watch::channel(false);
        let manager = MCPManager::new().with_startup_close(receiver);
        let owner = manager.clone();
        let startup = tokio::task::spawn_blocking(move || owner.connect_all(&configs));
        tokio::time::timeout(Duration::from_secs(8), async {
            while !marker.is_file() {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("fixture did not enter MCP handshake");
        close.send_replace(true);
        tokio::time::timeout(Duration::from_secs(3), startup)
            .await
            .expect("shutdown waited for the 30s MCP handshake deadline")
            .unwrap();
        {
            let servers = manager.servers.read();
            assert_eq!(servers.len(), 1);
            assert_eq!(servers["stalled"].status, "disconnected");
            assert!(servers["stalled"].session.is_none());
            assert!(!servers.contains_key("later"));
        }
        manager.shutdown();
    }
}
