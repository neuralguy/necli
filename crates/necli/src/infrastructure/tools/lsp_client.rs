use super::mcp_client::RuntimeLoop;
use crate::{
    application::workspace_context::{resolve_non_strict, resolve_path},
    core::{
        model_mapper::{json_dumps, value_text, truthy},
        models::{
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
        },
    },
    infrastructure::configuration::logger::logger,
};
use indexmap::IndexMap;
use parking_lot::{Mutex, RwLock};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    env, fs,
    path::{Path, PathBuf},
    process::Stdio,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc, Weak,
    },
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStdin, ChildStdout, Command},
    sync::{oneshot, watch, Mutex as AsyncMutex},
    task::{JoinHandle, JoinSet},
};

pub fn _lang_id_for_path(path: &Path) -> &'static str {
    match path
        .extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase()
        .as_str()
    {
        "py" | "pyi" => "python",
        "ts" => "typescript",
        "tsx" => "typescriptreact",
        "js" | "mjs" | "cjs" => "javascript",
        "jsx" => "javascriptreact",
        "go" => "go",
        "rs" => "rust",
        "c" | "h" => "c",
        "cpp" | "cc" | "hpp" | "hh" => "cpp",
        "java" => "java",
        "rb" => "ruby",
        "php" => "php",
        "lua" => "lua",
        _ => "plaintext",
    }
}
pub fn _uri_for_path(path: &Path) -> Result<String, String> {
    let resolved = resolve_non_strict(path).map_err(|e| e.to_string())?;
    url::Url::from_file_path(&resolved)
        .map(String::from)
        .map_err(|_| format!("Not an absolute path: {}", resolved.display()))
}
fn which(program: &str) -> Option<PathBuf> {
    if program.is_empty() {
        return None;
    }
    let path = Path::new(program);
    let dirs = if path.components().count() > 1 {
        vec![PathBuf::new()]
    } else {
        env::split_paths(&env::var_os("PATH").unwrap_or_default()).collect::<Vec<_>>()
    };
    let mut suffixes = vec![String::new()];
    if cfg!(windows) {
        suffixes.extend(
            env::var("PATHEXT")
                .unwrap_or_else(|_| ".COM;.EXE;.BAT;.CMD".into())
                .split(';')
                .filter(|s| !s.is_empty())
                .map(str::to_string),
        );
    }
    for dir in dirs {
        for ext in &suffixes {
            let candidate = dir.join(format!("{program}{ext}"));
            if !candidate.is_file() {
                continue;
            }
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                if !candidate
                    .metadata()
                    .is_ok_and(|m| m.permissions().mode() & 0o111 != 0)
                {
                    continue;
                }
            }
            return Some(candidate);
        }
    }
    None
}

pub fn windows_shim_command_for(
    resolved: &str,
    args: &[String],
    comspec: &str,
) -> Result<Option<Vec<String>>, String> {
    let ext = Path::new(resolved)
        .extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase();
    if !matches!(ext.as_str(), "cmd" | "bat") {
        return Ok(None);
    }
    let values = std::iter::once(resolved)
        .chain(args.iter().map(String::as_str))
        .collect::<Vec<_>>();
    if values
        .iter()
        .any(|arg| arg.contains(|c: char| "&|<>^()%!\"\r\n".contains(c)))
    {
        return Err(
            "Windows batch-server command and arguments cannot contain cmd.exe metacharacters"
                .into(),
        );
    }
    let spec = if comspec.is_empty() {
        "cmd.exe"
    } else {
        comspec
    };
    let cmd = values
        .iter()
        .map(|value| format!("\"{value}\""))
        .collect::<Vec<_>>()
        .join(" ");
    Ok(Some(vec![
        spec.into(),
        "/d".into(),
        "/s".into(),
        "/c".into(),
        format!("\"{cmd}\""),
    ]))
}
pub fn _windows_shim_command(
    command: &str,
    args: &[String],
) -> Result<Option<Vec<String>>, String> {
    if !cfg!(windows) {
        return Ok(None);
    }
    let resolved = which(command).unwrap_or_else(|| PathBuf::from(command));
    windows_shim_command_for(
        &resolved.to_string_lossy(),
        args,
        &env::var("COMSPEC").unwrap_or_default(),
    )
}
#[derive(Clone)]
pub struct LSPServer {
    pub id: String,
    pub config: JsonMap,
    pub status: String,
    pub error: String,
    pub root_path: Option<PathBuf>,
    connection: Option<Arc<Connection>>,
}
impl LSPServer {
    pub fn new(id: impl Into<String>, config: JsonMap, root_path: Option<PathBuf>) -> Self {
        Self {
            id: id.into(),
            config,
            status: "disconnected".into(),
            error: String::new(),
            root_path,
            connection: None,
        }
    }
}
pub fn _detect_root(file_path: &Path, markers: &[String]) -> PathBuf {
    let absolute = resolve_non_strict(file_path).unwrap_or_else(|_| file_path.to_path_buf());
    let cur = absolute.parent().unwrap_or(&absolute);
    cur.ancestors()
        .find(|dir| markers.iter().any(|marker| dir.join(marker).exists()))
        .unwrap_or(cur)
        .to_path_buf()
}
fn strings(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::to_string)
        .collect()
}
fn suffix(path: &Path) -> String {
    path.extension()
        .and_then(|s| s.to_str())
        .filter(|s| !s.is_empty())
        .map(|s| format!(".{s}"))
        .unwrap_or_default()
}

struct Connection {
    id: String,
    pid: Option<u32>,
    shim: bool,
    process: AsyncMutex<Child>,
    stdin: AsyncMutex<Option<ChildStdin>>,
    reader: Mutex<Option<JoinHandle<()>>>,
    reply_tasks: Mutex<JoinSet<()>>,
    next_id: AtomicU64,
    pending: Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>,
    opened: AsyncMutex<HashMap<PathBuf, i64>>,
    diagnostics: Mutex<HashMap<String, Vec<Value>>>,
    diag_events: Mutex<HashMap<String, watch::Sender<u64>>>,
}
impl Connection {
    async fn _start_async(server: &LSPServer) -> Result<Arc<Self>, String> {
        let command = server
            .config
            .get("command")
            .and_then(Value::as_str)
            .ok_or("Missing LSP command")?;
        let args = strings(server.config.get("args"));
        let shim = _windows_shim_command(command, &args)?;
        let mut process = if let Some(invocation) = &shim {
            let mut cmd = Command::new(&invocation[0]);
            cmd.args(&invocation[1..4]);
            #[cfg(windows)]
            cmd.raw_arg(&invocation[4]);
            #[cfg(not(windows))]
            cmd.arg(&invocation[4]);
            cmd
        } else {
            let mut cmd = Command::new(command);
            cmd.args(args);
            cmd
        };
        let root = server
            .root_path
            .as_ref()
            .ok_or_else(|| format!("lsp[{}]: root_path is None", server.id))?;
        for (k, v) in server
            .config
            .get("env")
            .and_then(Value::as_object)
            .into_iter()
            .flatten()
        {
            process.env(
                k,
                v.as_str().ok_or("LSP environment values must be strings")?,
            );
        }
        let mut child = process
            .current_dir(root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(|e| e.to_string())?;
        let stdout = child.stdout.take().ok_or("Missing LSP stdout")?;
        let connection = Arc::new(Self {
            id: server.id.clone(),
            pid: child.id(),
            shim: shim.is_some(),
            stdin: AsyncMutex::new(child.stdin.take()),
            process: AsyncMutex::new(child),
            reader: Default::default(),
            reply_tasks: Mutex::new(JoinSet::new()),
            next_id: AtomicU64::new(1),
            pending: Default::default(),
            opened: Default::default(),
            diagnostics: Default::default(),
            diag_events: Default::default(),
        });
        *connection.reader.lock() = Some(tokio::spawn(Self::_reader_loop(
            Arc::downgrade(&connection),
            stdout,
        )));
        let uri = _uri_for_path(root)?;
        let params = json!({
            "processId":std::process::id(),"rootUri":uri,"rootPath":root,
            "capabilities":{"textDocument":{"synchronization":{"didSave":true}},"workspace":{"workspaceFolders":true}},
            "workspaceFolders":[{"uri":uri,"name":root.file_name().unwrap_or_default().to_string_lossy()}],
            "clientInfo":{"name":"necli-api","version":"1.0"},
            "initializationOptions":server.config.get("initialization_options").filter(|v|truthy(v)).cloned().unwrap_or_else(||json!({}))
        });
        connection._request("initialize", params, 20.0).await?;
        connection._notify("initialized", json!({})).await?;
        if let Some(settings) = server.config.get("settings").filter(|s| truthy(s)) {
            connection
                ._notify(
                    "workspace/didChangeConfiguration",
                    json!({"settings":settings}),
                )
                .await?;
        }
        Ok(connection)
    }

    async fn _reader_loop(owner: Weak<Self>, stdout: ChildStdout) {
        let mut input = BufReader::new(stdout);
        let read = async {
            loop {
                let mut length = 0usize;
                loop {
                    let mut line = Vec::new();
                    if input
                        .read_until(b'\n', &mut line)
                        .await
                        .map_err(|e| e.to_string())?
                        == 0
                    {
                        return Ok::<(), String>(());
                    }
                    let line = String::from_utf8_lossy(&line);
                    let line = line.trim_end_matches(['\r', '\n']);
                    if line.is_empty() {
                        break;
                    }
                    if let Some((key, value)) = line.split_once(':') {
                        if key.trim().eq_ignore_ascii_case("content-length") {
                            length = value.trim().parse::<usize>().map_err(|e| e.to_string())?;
                        }
                    }
                }
                if length == 0 {
                    continue;
                }
                let mut bytes = Vec::new();
                bytes.try_reserve_exact(length).map_err(|e| e.to_string())?;
                bytes.resize(length, 0);
                input
                    .read_exact(&mut bytes)
                    .await
                    .map_err(|e| e.to_string())?;
                let Some(server) = owner.upgrade() else {
                    return Ok(());
                };
                match serde_json::from_slice(&bytes) {
                    Ok(message) => server._dispatch(message),
                    Err(e) => logger.warning(&format!("lsp[{}] bad json: {e}", server.id)),
                }
            }
        };
        let result = read.await;
        if let Some(server) = owner.upgrade() {
            if let Err(e) = result {
                logger.warning(&format!("lsp[{}] reader crashed: {e}", server.id));
            }
            server.reader_stopped();
        }
    }
    fn reader_stopped(&self) {
        for (_, reply) in self.pending.lock().drain() {
            let _ = reply.send(Err(format!(
                "ConnectionError: LSP server '{}' reader stopped",
                self.id
            )));
        }
    }
    fn _dispatch(self: &Arc<Self>, msg: Value) {
        if let Some(id) = msg.get("id") {
            if msg.get("result").is_some() || msg.get("error").is_some() {
                if let Some(id) = id.as_u64() {
                    if let Some(reply) = self.pending.lock().remove(&id) {
                        let _ = reply.send(if let Some(e) = msg.get("error") {
                            Err(value_text(e))
                        } else {
                            Ok(msg["result"].clone())
                        });
                    }
                }
                return;
            }
            if msg.get("method").is_some() {
                self._reply_to_server_request(id.clone());
                return;
            }
        }
        if msg["method"] == "textDocument/publishDiagnostics" {
            let params = &msg["params"];
            let uri = params["uri"].as_str().unwrap_or_default();
            let diagnostics = params["diagnostics"]
                .as_array()
                .cloned()
                .unwrap_or_default();
            self.diagnostics.lock().insert(uri.into(), diagnostics);
            if let Some(event) = self.diag_events.lock().get(uri) {
                event.send_modify(|n| *n = n.wrapping_add(1));
            }
        }
    }
    fn _reply_to_server_request(self: &Arc<Self>, id: Value) {
        let owner = Arc::downgrade(self);
        let mut replies = self.reply_tasks.lock();
        while replies.try_join_next().is_some() {}
        replies.spawn(async move {
            if let Some(server) = owner.upgrade() {
                if let Err(e) = server
                    ._send(json!({"jsonrpc":"2.0","id":id,"result":null}))
                    .await
                {
                    logger.debug(&format!(
                        "lsp[{}] reply to server request id={id} failed: {e}",
                        server.id
                    ))
                }
            }
        });
    }
    async fn _send(&self, msg: Value) -> Result<(), String> {
        let body = json_dumps(&msg, false);
        let packet = format!("Content-Length: {}\r\n\r\n{body}", body.len());
        let mut stdin = self.stdin.lock().await;
        let writer = stdin.as_mut().ok_or("LSP stdin closed")?;
        writer
            .write_all(packet.as_bytes())
            .await
            .map_err(|e| e.to_string())?;
        writer.flush().await.map_err(|e| e.to_string())
    }
    async fn _request(&self, method: &str, params: Value, timeout: f64) -> Result<Value, String> {
        let rid = self.next_id.fetch_add(1, Ordering::Relaxed);
        let (reply, rx) = oneshot::channel();
        self.pending.lock().insert(rid, reply);
        struct Pending<'a>(&'a Connection, u64);
        impl Drop for Pending<'_> {
            fn drop(&mut self) {
                self.0.pending.lock().remove(&self.1);
            }
        }
        let _pending = Pending(self, rid);
        self._send(json!({"jsonrpc":"2.0","id":rid,"method":method,"params":params}))
            .await?;
        tokio::time::timeout(Duration::from_secs_f64(timeout), rx)
            .await
            .map_err(|_| format!("LSP request '{method}' timed out after {timeout:.1}s"))?
            .map_err(|_| format!("LSP server '{}' reader stopped", self.id))?
    }
    async fn _notify(&self, method: &str, params: Value) -> Result<(), String> {
        self._send(json!({"jsonrpc":"2.0","method":method,"params":params}))
            .await
    }
    async fn _ensure_open(&self, file_path: &Path) -> Result<(), String> {
        let path = resolve_non_strict(file_path).map_err(|e| e.to_string())?;
        let mut opened = self.opened.lock().await;
        if opened.contains_key(&path) {
            return Ok(());
        }
        let bytes =
            fs::read(file_path).map_err(|e| format!("cannot read {}: {e}", file_path.display()))?;
        let text = String::from_utf8_lossy(&bytes)
            .replace("\r\n", "\n")
            .replace('\r', "\n");
        opened.insert(path, 1);
        self._notify("textDocument/didOpen",json!({
            "textDocument":{"uri":_uri_for_path(file_path)?,"languageId":_lang_id_for_path(file_path),"version":1,"text":text}
        })).await
    }
    async fn _action_async(&self, path: &Path, action: &str) -> Result<String, String> {
        self._ensure_open(path).await?;
        if action != "diagnostics" {
            return Err(format!("ValueError: unknown action {action}"));
        }
        let uri = _uri_for_path(path)?;
        let mut waiter = self
            .diag_events
            .lock()
            .entry(uri.clone())
            .or_insert_with(|| watch::channel(0).0)
            .subscribe();
        struct Waiter<'a>(&'a Connection, &'a str);
        impl Drop for Waiter<'_> {
            fn drop(&mut self) {
                let mut events = self.0.diag_events.lock();
                if events.get(self.1).is_some_and(|s| s.receiver_count() <= 1) {
                    events.remove(self.1);
                }
            }
        }
        let _waiter = Waiter(self, &uri);
        let resolved = resolve_non_strict(path).map_err(|e| e.to_string())?;
        {
            let mut opened = self.opened.lock().await;
            if opened.contains_key(&resolved) {
                self._notify("textDocument/didClose", json!({"textDocument":{"uri":uri}}))
                    .await?;
                opened.remove(&resolved);
            }
        }
        self._ensure_open(path).await?;
        let _ = tokio::time::timeout(Duration::from_secs(4), waiter.changed()).await;
        let diagnostics = self
            .diagnostics
            .lock()
            .get(&uri)
            .cloned()
            .unwrap_or_default();
        Ok(_format_diagnostics(&diagnostics, path))
    }

    async fn _shutdown_async(&self) {
        let mut replies = std::mem::replace(&mut *self.reply_tasks.lock(), JoinSet::new());
        replies.shutdown().await;
        let _ = self._request("shutdown", json!({}), 2.0).await;
        let _ = self._notify("exit", json!({})).await;
        let reader = self.reader.lock().take();
        if let Some(reader) = reader {
            reader.abort();
            let _ = reader.await;
        }
        self.reader_stopped();
        if let Some(mut stdin) = self.stdin.lock().await.take() {
            let _ = stdin.shutdown().await;
        }
        let mut child = self.process.lock().await;
        if self.shim && cfg!(windows) {
            if let Some(pid) = child.id() {
                let result = tokio::time::timeout(
                    Duration::from_secs(10),
                    Command::new("taskkill.exe")
                        .args(["/PID", &pid.to_string(), "/T", "/F"])
                        .kill_on_drop(true)
                        .output(),
                )
                .await;
                if !matches!(result,Ok(Ok(ref out)) if out.status.success()) {
                    logger.warning(&format!("lsp process tree cleanup failed pid={pid}"));
                }
            }
            let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;
        } else {
            #[cfg(unix)]
            if let Some(pid) = child.id() {
                terminate(pid);
            }
            #[cfg(not(unix))]
            let _ = child.start_kill();
            if tokio::time::timeout(Duration::from_secs(2), child.wait())
                .await
                .is_err()
            {
                if let Err(e) = child.kill().await {
                    logger.warning(&format!("lsp proc kill failed pid={:?}: {e}", self.pid));
                }
            }
        }
    }
}
#[cfg(unix)]
#[allow(unsafe_code)]
fn terminate(pid: u32) {
    // SAFETY: this is the owned LSP subprocess PID, before it has been reaped.
    unsafe {
        libc::kill(pid as libc::pid_t, libc::SIGTERM);
    }
}
pub struct LSPManager {
    pub servers: RwLock<IndexMap<String, LSPServer>>,
    pub _configs: RwLock<Vec<JsonMap>>,
    runtime: RuntimeLoop,
    servers_lock: Mutex<()>,
}
impl Default for LSPManager {
    fn default() -> Self {
        Self::new()
    }
}
impl LSPManager {
    pub fn new() -> Self {
        Self {
            servers: Default::default(),
            _configs: Default::default(),
            runtime: RuntimeLoop::new("LSP"),
            servers_lock: Default::default(),
        }
    }
    pub fn loop_running(&self) -> bool {
        self.runtime.running()
    }
    pub fn init_from_configs(&self, configs: &[JsonMap]) {
        self.init_from_configs_with(configs, |cmd| which(cmd).is_some());
    }
    pub fn init_from_configs_with(&self, configs: &[JsonMap], available: impl Fn(&str) -> bool) {
        let mut selected = vec![];
        for cfg in configs {
            if !cfg.get("enabled").is_none_or(truthy) {
                continue;
            }
            let command = cfg
                .get("command")
                .and_then(Value::as_str)
                .unwrap_or_default();
            if command.is_empty() || !available(command) {
                logger.debug(&format!(
                    "lsp: skip '{}' (command '{command}' not in PATH)",
                    cfg.get("id").map(value_text).unwrap_or_else(|| "None".into())
                ));
                continue;
            }
            selected.push(cfg.clone());
        }
        logger.info(&format!(
            "lsp: {} server(s) configured (lazy start)",
            selected.len()
        ));
        *self._configs.write() = selected;
    }
    pub fn _find_config_for(&self, file_path: &Path) -> Option<JsonMap> {
        let ext = suffix(file_path).to_lowercase();
        self._configs
            .read()
            .iter()
            .find(|cfg| {
                cfg.get("extensions")
                    .and_then(Value::as_array)
                    .is_some_and(|items| items.iter().any(|e| e == &ext))
            })
            .cloned()
    }
    pub fn _ensure_server(&self, file_path: &Path) -> Option<LSPServer> {
        let config = self._find_config_for(file_path)?;
        let root = _detect_root(file_path, &strings(config.get("root_markers")));
        let key = format!("{}@{}", config.get("id")?.as_str()?, root.display());
        let _guard = self.servers_lock.lock();
        if let Some(server) = self
            .servers
            .read()
            .get(&key)
            .filter(|s| s.status == "connected")
        {
            return Some(server.clone());
        }
        let mut server = LSPServer::new(key.clone(), config, Some(root.clone()));
        let start = server.clone();
        let result = self
            .runtime
            ._submit(async move { Connection::_start_async(&start).await }, 30.0);
        match result {
            Ok(connection) => {
                server.connection = Some(connection);
                server.status = "connected".into();
                self.servers.write().insert(key.clone(), server.clone());
                logger.info(&format!("lsp connected: {key} (root={})", root.display()));
                Some(server)
            }
            Err(error) => {
                server.status = "error".into();
                server.error = error.clone();
                self.servers.write().insert(key.clone(), server);
                logger.warning(&format!("lsp start '{key}' failed: {error}"));
                None
            }
        }
    }
    pub fn _unavailable_reason(&self, file_path: &Path) -> String {
        let ext = suffix(file_path);
        let suffix = if ext.is_empty() {
            "(no extension)"
        } else {
            ext.as_str()
        };
        let fallback = " Use read to locate the symbol instead.";
        let Some(cfg) = self._find_config_for(file_path) else {
            return format!("No LSP server configured for {suffix} files (check .data/lsp_servers.json).{fallback}");
        };
        let root = _detect_root(file_path, &strings(cfg.get("root_markers")));
        let id = cfg.get("id").and_then(Value::as_str).unwrap_or_default();
        let key = format!("{id}@{}", root.display());
        let servers = self.servers.read();
        let error = servers
            .get(&key)
            .map(|s| s.error.as_str())
            .filter(|s| !s.is_empty())
            .unwrap_or("failed to start");
        format!("LSP server '{id}' could not start ({error}).{fallback}")
    }
    pub fn _run_action(
        &self,
        file_path_str: &str,
        line: i64,
        character: i64,
        action: &str,
    ) -> Result<ToolResult, String> {
        let path = resolve_path(file_path_str, None)?;
        if !path.exists() {
            return Ok(error_result(
                action,
                format!("Файл не найден: {file_path_str}"),
            ));
        }
        let Some(server) = self._ensure_server(&path) else {
            return Ok(error_result(action, self._unavailable_reason(&path)));
        };
        let connection = server.connection.ok_or("LSP server has no connection")?;
        let (target, operation) = (path.clone(), action.to_string());
        match self.runtime._submit(
            async move { connection._action_async(&target, &operation).await },
            20.0,
        ) {
            Ok(output) => Ok(ToolResult {
                name: format!("lsp_{action}"),
                status: "ok".into(),
                output,
                command: format!(
                    "{} {action} {}:{line}:{character}",
                    server.id,
                    path.display()
                ),
                ..Default::default()
            }),
            Err(error) => {
                logger.warning(&format!("lsp_{action} failed: {error}"));
                let reason = if error.contains("Error: ") {
                    error
                } else {
                    format!("RuntimeError: {error}")
                };
                Ok(error_result(
                    action,
                    format!("LSP {action} failed: {reason}"),
                ))
            }
        }
    }
    pub fn shutdown(&self) {
        let _guard = self.servers_lock.lock();
        let servers = std::mem::take(&mut *self.servers.write());
        for (_, server) in servers {
            self.stop_server(server);
        }
        self.runtime.stop();
    }
    fn stop_server(&self, server: LSPServer) {
        if let Some(connection) = server.connection {
            if let Err(e) = self.runtime._submit(
                async move {
                    connection._shutdown_async().await;
                    Ok(())
                },
                5.0,
            ) {
                logger.debug(&format!("lsp shutdown '{}' error: {e}", server.id));
            }
        }
    }
    pub fn list_servers_info(&self) -> Vec<JsonMap> {
        self.servers
            .read()
            .values()
            .map(|s| {
                let pid = s.connection.as_ref().and_then(|c| c.pid);
                json!({"id":s.id,"status":s.status,"error":s.error,"root":s.root_path,
                "command":s.config.get("command"),"pid":pid,"rss_kb":pid.and_then(_read_proc_rss)})
                .as_object()
                .unwrap()
                .clone()
            })
            .collect()
    }
    pub fn disconnect_by_key(&self, key: &str) {
        let _guard = self.servers_lock.lock();
        let server = self.servers.write().shift_remove(key);
        if let Some(server) = server {
            self.stop_server(server);
        }
    }
}
pub fn _read_proc_rss(pid: u32) -> Option<u64> {
    fs::read_to_string(format!("/proc/{pid}/status"))
        .ok()?
        .lines()
        .find(|line| line.starts_with("VmRSS:"))?
        .split_whitespace()
        .nth(1)?
        .parse()
        .ok()
}
pub fn _format_diagnostics(diags: &[Value], path: &Path) -> String {
    if diags.is_empty() {
        return "Всё корректно ✓".into();
    }
    let mut lines = vec![format!("{}: {} диагностик", path.display(), diags.len())];
    for d in diags {
        let severity = match d["severity"].as_i64() {
            Some(1) => "ERROR",
            Some(2) => "WARN",
            Some(3) => "INFO",
            Some(4) => "HINT",
            _ => "?",
        };
        let start = &d["range"]["start"];
        let line = start["line"].as_i64().unwrap_or_default() + 1;
        let ch = start["character"].as_i64().unwrap_or_default();
        let message = d["message"].as_str().unwrap_or_default().replace('\n', " ");
        let source = d["source"].as_str().unwrap_or_default();
        let code = if truthy(&d["code"]) {
            format!(":{}", value_text(&d["code"]))
        } else {
            String::new()
        };
        let tag = if source.is_empty() && code.is_empty() {
            String::new()
        } else {
            format!("[{source}{code}]")
        };
        lines.push(
            format!("  {severity} {line}:{ch} {tag} {}", message.trim())
                .trim_end()
                .to_string(),
        );
    }
    lines.join("\n")
}
fn error_result(action: &str, output: String) -> ToolResult {
    ToolResult {
        name: format!("lsp_{action}"),
        status: "error".into(),
        output,
        exit_code: 1,
        command: format!("lsp_{action}"),
        ..Default::default()
    }
}
pub fn _exec_action(
    call: &ToolCall,
    action: &str,
    manager: &LSPManager,
) -> Result<ToolResult, String> {
    let Some(path) = call
        .args
        .get("path")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
    else {
        return Ok(error_result(action, "LSP requires a non-empty path".into()));
    };
    let line = call.args.get("line").map_or(Some(1), Value::as_i64);
    let character = call.args.get("character").map_or(Some(0), Value::as_i64);
    let (Some(line), Some(character)) = (line.filter(|n| *n >= 1), character.filter(|n| *n >= 0))
    else {
        return Ok(error_result(
            action,
            "LSP position requires line >= 1 and character >= 0 (integers)".into(),
        ));
    };
    manager._run_action(path, line, character, action)
}
pub fn execute_lsp_diagnostics(
    call: &ToolCall,
    manager: &LSPManager,
) -> Result<ToolResult, String> {
    _exec_action(call, "diagnostics", manager)
}
pub fn init_lsp_from_config(manager: &LSPManager, configs: &[JsonMap]) -> i64 {
    manager.init_from_configs(configs);
    manager._configs.read().len() as i64
}
