use crate::{
    application::workspace_context::{resolve_non_strict, sandbox_roots, SandboxDenied},
    core::{
        model_mapper::{json_dumps, string_repr},
        models::{
            effects::ResourceEffect,
            permission::{PermissionRequest, RiskAssessment},
            tools::{ToolCall, ToolResult},
        },
        ports::{background::BackgroundProcessControl, cancellation::CancellationSource},
    },
    infrastructure::{
        configuration::logger::{debug, logger},
        tools::{
            runtime::sandbox::{launcher, sandbox_shell_args, sandbox_shell_args_with},
            shell_process::{
                decode_text, exit_code, shell_cli_command, spawn_owned, terminate_process_tree,
            },
        },
    },
};
use indexmap::IndexMap;
use regex::Regex;
use serde_json::{json, Value};
use std::{
    env,
    io::{self, Read},
    path::{Component, Path, PathBuf},
    process::{Child, ExitStatus, Stdio},
    sync::{
        mpsc::{self, Receiver},
        Arc, LazyLock,
    },
    time::{Duration, Instant},
};
use wait_timeout::ChildExt;
pub const _FOREGROUND_TIMEOUT_SECONDS: f64 = 60.0;
pub const SUBAGENT_FOREGROUND_TIMEOUT_SECONDS: f64 = 300.0;

fn norm(path: &Path) -> String {
    let mut result = PathBuf::new();
    for c in path.components() {
        match c {
            Component::CurDir => {}
            Component::ParentDir if result.file_name().is_some_and(|s| s != "..") => {
                result.pop();
            }
            Component::ParentDir if result.has_root() => {}
            _ => result.push(c.as_os_str()),
        }
    }
    let text = result.to_string_lossy().to_string();
    if cfg!(windows) {
        text.to_lowercase()
    } else {
        text
    }
}
pub fn shell_environment(working_dir: &str) -> IndexMap<String, String> {
    shell_environment_with(
        working_dir,
        env::vars_os()
            .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
            .collect(),
    )
}
pub fn shell_environment_with(
    working_dir: &str,
    mut env: IndexMap<String, String>,
) -> IndexMap<String, String> {
    env.retain(|key, _| !key.eq_ignore_ascii_case("NECLI_API_KEY"));
    if env.get("CARGO_PKG_NAME").map(String::as_str) == Some("necli")
        && env.get("CARGO_MANIFEST_DIR").is_some_and(|dir| {
            Path::new(env!("CARGO_MANIFEST_DIR")).with_file_name("necli") == Path::new(dir)
        })
    {
        env.retain(|key, _| {
            !key.starts_with("CARGO_PKG_")
                && !matches!(
                    key.as_str(),
                    "CARGO_MANIFEST_DIR" | "CARGO_MANIFEST_PATH" | "OUT_DIR"
                )
        });
    }

    let bin = if cfg!(windows) { "Scripts" } else { "bin" };
    let inherited = env.shift_remove("VIRTUAL_ENV");
    let path = env.get("PATH").map(String::as_str).unwrap_or_default();
    let mut parts = env::split_paths(path)
        .filter(|p| !p.as_os_str().is_empty())
        .collect::<Vec<_>>();
    if let Some(venv) = inherited.filter(|v| !v.is_empty()) {
        let inherited_norm = norm(&Path::new(&venv).join(bin));
        parts.retain(|p| norm(p) != inherited_norm);
    }
    for name in [".venv", "venv"] {
        let venv = Path::new(working_dir).join(name);
        let bindir = venv.join(bin);
        if bindir.is_dir() {
            env.insert("VIRTUAL_ENV".into(), venv.to_string_lossy().into());
            let normalized = norm(&bindir);
            parts.retain(|p| norm(p) != normalized);
            parts.insert(0, bindir);
            break;
        }
    }
    env.insert(
        "PATH".into(),
        env::join_paths(&parts)
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned(),
    );
    if cfg!(windows) {
        env.insert("PYTHONUTF8".into(), "1".into());
        env.insert("PYTHONIOENCODING".into(), "utf-8".into());
    } else {
        env.insert("LC_ALL".into(), "C.UTF-8".into());
        env.insert("LANG".into(), "C.UTF-8".into());
    }
    env
}
pub fn _strip_quoted(command: &str) -> String {
    static QUOTES: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?s)'[^']*'|"[^"]*""#).unwrap());
    if shlex::split(command).is_none() {
        return command.into();
    }
    QUOTES.replace_all(command, "").into_owned()
}
pub fn _is_file_write_via_shell(command: &str) -> Option<&'static str> {
    is_file_write_via_shell_for(command, cfg!(windows))
}
pub fn is_file_write_via_shell_for(command: &str, windows: bool) -> Option<&'static str> {
    static HERE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?s)(?:cat|tee)\s+.*?<<\s*['"]?\w+['"]?"#).unwrap());
    static CAT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"cat\s+>"#).unwrap());
    static TEE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?:^|\||&&|;)\s*tee\b(?:\s+-\w+)*\s+\S"#).unwrap());
    static WIN: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?i)(?:\bset-content\b|\badd-content\b|\bout-file\b|\bnew-item\b|\bclear-content\b)\s+|(?:^|[^<>])>{1,2}\s*\S"#).unwrap()
    });
    let command = _strip_quoted(command);
    if HERE.is_match(&command) {
        return Some("REJECTED: Do not use heredoc (<<EOF) to write files. Use the native create_file tool instead");
    }
    if CAT.is_match(&command) {
        return Some(
            "REJECTED: Do not use 'cat >' to write files. Use the create_file tool instead",
        );
    }
    if TEE.is_match(&command) {
        return Some("REJECTED: Do not use 'tee' to write files. Use the create_file tool instead");
    }
    if windows && WIN.is_match(&command) {
        return Some("REJECTED: Do not write files through PowerShell shell commands. Use the create_file tool instead");
    }
    None
}
pub fn _is_blocked(command: &str) -> Option<String> {
    is_blocked_for(command, cfg!(windows))
}
pub fn is_blocked_for(command: &str, windows: bool) -> Option<String> {
    static ROOT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?i)\brm\b\s+.*?(?:-rf|-r\s+-f)\s+/(?:\s|$|[;&|>`\n#])"#).unwrap()
    });
    static SUDO: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)(?:^|[;&|`\n(])\s*sudo\b"#).unwrap());
    static WINDOWS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)\b(format|diskpart|bcdedit|cipher\s+/w)\b"#).unwrap());
    static WIN_ROOT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?i)\b(remove-item|rmdir|rd|del|erase|rm)\b[^\n;&|]*(?:[a-z]:[\\/](?:\*|(?:[\s'\";]|$))|\\\\[^\\\s]+\\[^\\\s]+\\\*)"#).unwrap()
    });
    let lower = command.to_lowercase();
    for blocked in [
        "rm -rf /*",
        "mkfs",
        "dd if=/dev/zero",
        ":(){ :|:& };:",
        "> /dev/sda",
    ] {
        if lower.contains(blocked) {
            return Some(format!("Blocked destructive command: '{blocked}'"));
        }
    }
    if ROOT.is_match(command) {
        return Some("Blocked destructive command: 'rm -rf /'".into());
    }
    if SUDO.is_match(&_strip_quoted(command)) {
        return Some("Blocked sudo command. Use tools directly without sudo".into());
    }
    if windows {
        if WINDOWS.is_match(command) {
            return Some("Blocked destructive Windows system command".into());
        }
        if WIN_ROOT.is_match(command) {
            return Some("Blocked destructive Windows root deletion command".into());
        }
    }
    None
}

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    assess_permission_for(call, cfg!(windows))
}
pub fn assess_permission_for(call: &ToolCall, windows: bool) -> PermissionRequest {
    static DANGER: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?xi)\b rm\s+(-\w*\s+)*-\w*[rf] | \bshred\b | \bmkfs | \bdd\s+if= | \bfdisk\b | :\(\)\s*\{ | \bchmod\s+-?R?\s*777 | \bchown\s+-R\b | >\s*/dev/(sd|nvme|disk) | \bkill\s+-9\b | \bpkill\b | \bkillall\b | \bsudo\b | \bsu\s+-\b | \bgit\s+(push\s+.*--force|reset\s+--hard|clean\s+-\w*[fd]) | \b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|)sh | \bshutdown\b | \breboot\b | \bsystemctl\s+(stop|disable|mask)\b | \bdocker\s+(rm|rmi|system\s+prune)\b | \bnpm\s+publish\b | \bDROP\s+(TABLE|DATABASE)\b | \bTRUNCATE\s+TABLE\b | \bhistory\s+-c\b | \bcrontab\s+-r\b"#).unwrap()
    });
    static WIN: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?i)\b(format|diskpart|bcdedit|remove-item|rmdir|rd|del|erase|stop-process|taskkill|clear-disk|initialize-disk|format-volume)\b|\bcipher\s+/w\b"#).unwrap()
    });
    let command = call
        .args
        .get("command")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let destructive = DANGER.is_match(command) || windows && WIN.is_match(command);
    let risk = if destructive {
        RiskAssessment {
            level: "destructive".into(),
            facts: vec!["Command may perform a destructive or privileged operation".into()],
        }
    } else {
        RiskAssessment {
            level: "read_only".into(),
            ..Default::default()
        }
    };
    PermissionRequest {
        risk,
        operation: call.tool_name.clone(),
        resources: vec![command.into()],
        parameters: json!({"command":command,"background":call.args.get("background")})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    }
}
fn drain(mut pipe: impl Read + Send + 'static) -> Receiver<io::Result<String>> {
    let (sender, receiver) = mpsc::channel();
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        let result = pipe.read_to_end(&mut bytes).map(|_| decode_text(&bytes));
        let _ = sender.send(result);
    });
    receiver
}
struct Pipes {
    stdout: Receiver<io::Result<String>>,
    stderr: Receiver<io::Result<String>>,
    out: Option<String>,
    err: Option<String>,
}
impl Pipes {
    fn communicate(
        &mut self,
        process: &mut Child,
        timeout: Duration,
    ) -> io::Result<Option<(ExitStatus, String, String)>> {
        let start = Instant::now();
        let Some(status) = process.wait_timeout(timeout)? else {
            return Ok(None);
        };
        for (stream, value) in [(&self.stdout, &mut self.out), (&self.stderr, &mut self.err)] {
            if value.is_none() {
                match stream.recv_timeout(timeout.saturating_sub(start.elapsed())) {
                    Ok(data) => *value = Some(data?),
                    Err(mpsc::RecvTimeoutError::Disconnected) => {
                        return Err(io::Error::other("Output pipe disconnected"))
                    }
                    Err(mpsc::RecvTimeoutError::Timeout) => return Ok(None),
                }
            }
        }
        Ok(Some((
            status,
            self.out.take().unwrap(),
            self.err.take().unwrap(),
        )))
    }
}
fn process_effect(id: &str) -> Vec<ResourceEffect> {
    vec![ResourceEffect {
        kind: "process".into(),
        resource: id.into(),
        ..Default::default()
    }]
}

pub fn execute_shell(
    call: &ToolCall,
    background: &dyn BackgroundProcessControl,
    working_directory: &Path,
    cancel_source: Option<&dyn CancellationSource>,
    foreground_timeout_seconds: f64,
) -> Result<ToolResult, String> {
    execute_shell_for(
        call,
        background,
        working_directory,
        cancel_source,
        foreground_timeout_seconds,
        cfg!(windows),
    )
}
pub fn execute_shell_for(
    call: &ToolCall,
    background: &dyn BackgroundProcessControl,
    working_directory: &Path,
    cancel_source: Option<&dyn CancellationSource>,
    foreground_timeout_seconds: f64,
    windows: bool,
) -> Result<ToolResult, String> {
    execute_shell_with_sandbox(
        call,
        background,
        working_directory,
        cancel_source,
        foreground_timeout_seconds,
        windows,
        sandbox_shell_args,
    )
}

pub fn execute_shell_with_sandbox(
    call: &ToolCall,
    background: &dyn BackgroundProcessControl,
    working_directory: &Path,
    cancel_source: Option<&dyn CancellationSource>,
    foreground_timeout_seconds: f64,
    windows: bool,
    prepare_argv: impl FnOnce(
        &str,
        &Path,
        &[PathBuf],
        &IndexMap<String, String>,
    ) -> Result<Vec<String>, SandboxDenied>,
) -> Result<ToolResult, String> {
    let command = call
        .args
        .get("command")
        .and_then(Value::as_str)
        .ok_or("missing command")?;
    let error = |output: String| ToolResult {
        name: call.tool_name.clone(),
        status: "error".into(),
        output,
        exit_code: -1,
        command: command.into(),
        ..Default::default()
    };
    if let Some(blocked) = is_blocked_for(command, windows) {
        return Ok(error(blocked));
    }
    if let Some(hint) = is_file_write_via_shell_for(command, windows) {
        return Ok(error(hint.into()));
    }
    let working_dir = working_directory.to_string_lossy().into_owned();
    let roots = sandbox_roots();
    let mut env = if roots.as_ref().is_none_or(|roots| {
        resolve_non_strict(working_directory)
            .is_ok_and(|dir| roots.iter().any(|r| dir.starts_with(r)))
    }) {
        shell_environment(&working_dir)
    } else {
        IndexMap::from([(
            "PATH".into(),
            if cfg!(windows) {
                ".;C:\\bin"
            } else {
                "/bin:/usr/bin"
            }
            .into(),
        )])
    };
    let argv = if let Some(roots) = roots {
        let args = prepare_argv(command, working_directory, &roots, &env)?;
        env.clear();
        Some(args)
    } else {
        None
    };
    if call
        .args
        .get("background")
        .and_then(Value::as_bool)
        .ok_or("missing background")?
    {
        let id = background.start_background(
            command,
            &working_dir,
            env,
            &call.id,
            true,
            true,
            3600.0,
            argv,
            false,
        )?;
        return Ok(ToolResult {
            name: call.tool_name.clone(),
            status: "ok".into(),
            output: json_dumps(&json!({"task_id":id,"status":"running"}), false),
            command: command.into(),
            result_kind: "process".into(),
            data: json!({"background_task_id":id})
                .as_object()
                .unwrap()
                .clone(),
            effects: process_effect(&id),
            ..Default::default()
        });
    }
    let timeout = foreground_timeout_seconds;
    if let Some(scope) = cancel_source {
        let id = background.start_background(
            command,
            &working_dir,
            env,
            "",
            false,
            false,
            timeout,
            argv,
            false,
        )?;
        scope.bind_job(&id);
        struct Bound<'a>(&'a dyn CancellationSource, &'a str);
        impl Drop for Bound<'_> {
            fn drop(&mut self) {
                self.0.clear_job(self.1);
            }
        }
        let _bound = Bound(scope, &id);
        let mut result = background.wait_background_result(&id);
        result.name = call.tool_name.clone();
        result.result_kind = "process".into();
        result.effects = process_effect(&id);
        return Ok(result);
    }
    debug(
        "tool.shell.start",
        json!({"command":command.chars().take(100).collect::<String>(),"cwd":working_dir})
            .as_object()
            .unwrap(),
    );
    let run = || -> io::Result<ToolResult> {
        let mut cmd = shell_cli_command(command, argv.as_deref())?;
        cmd.current_dir(working_directory)
            .env_clear()
            .envs(env)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let (mut child, job) = spawn_owned(&mut cmd)?;
        let mut pipes = Pipes {
            stdout: drain(child.stdout.take().unwrap()),
            stderr: drain(child.stderr.take().unwrap()),
            out: None,
            err: None,
        };
        let effects = process_effect(&child.id().to_string());
        let deadline = Duration::try_from_secs_f64(timeout.max(0.0)).unwrap_or(Duration::MAX);
        let Some((status, stdout, stderr)) = pipes.communicate(&mut child, deadline)? else {
            terminate_process_tree(&mut child, &job, false)?;
            let grace = Duration::from_secs(2);
            let mut partial = pipes.communicate(&mut child, grace)?;
            if partial.is_none() {
                terminate_process_tree(&mut child, &job, true)?;
                partial = pipes.communicate(&mut child, grace)?;
            }
            logger.warning(&format!(
                "Shell timed out after {timeout} seconds: {}",
                string_repr(&command.chars().take(200).collect::<String>())
            ));
            let mut output =
                format!("Command exceeded the {timeout}s foreground timeout and was killed");
            if timeout != SUBAGENT_FOREGROUND_TIMEOUT_SECONDS {
                output.push_str(". Rerun it with background=true for long-running tasks");
            }
            if let Some((_, out, err)) = partial {
                if !out.is_empty() {
                    output.push_str(&format!("\n[partial stdout]\n{out}"));
                }
                if !err.is_empty() {
                    output.push_str(&format!("\n[partial stderr]\n{err}"));
                }
            }
            return Ok(ToolResult {
                result_kind: "process".into(),
                effects,
                ..error(output)
            });
        };
        let code = exit_code(status) as i64;
        debug("tool.shell.end",json!({"exit_code":code,"stdout_len":stdout.chars().count(),"stderr_len":stderr.chars().count()}).as_object().unwrap());
        let mut parts = vec![];
        if !stdout.is_empty() {
            parts.push(stdout);
        }
        if !stderr.is_empty() {
            parts.push(format!("[stderr]\n{stderr}"));
        }
        Ok(ToolResult {
            name: call.tool_name.clone(),
            status: if code == 0 { "ok" } else { "error" }.into(),
            output: if parts.is_empty() {
                "(no output)".into()
            } else {
                parts.join("\n")
            },
            exit_code: code,
            command: command.into(),
            result_kind: "process".into(),
            effects,
            ..Default::default()
        })
    };
    Ok(run().unwrap_or_else(|e| {
        logger.warning(&format!("shell crashed: {e}"));
        error(format!("Error: {e}"))
    }))
}
pub struct ShellTool {
    pub background: Arc<dyn BackgroundProcessControl>,
    pub foreground_timeout_seconds: f64,
}
impl ShellTool {
    pub fn new(
        background: Arc<dyn BackgroundProcessControl>,
        foreground_timeout_seconds: f64,
    ) -> Self {
        Self {
            background,
            foreground_timeout_seconds,
        }
    }
    pub fn execute(
        &self,
        call: &ToolCall,
        working_directory: &Path,
        cancel_source: Option<&dyn CancellationSource>,
    ) -> Result<ToolResult, String> {
        self.execute_with_attachments(call, working_directory, cancel_source, None)
    }
    pub fn execute_with_attachments(
        &self,
        call: &ToolCall,
        working_directory: &Path,
        cancel_source: Option<&dyn CancellationSource>,
        attachments: Option<&Path>,
    ) -> Result<ToolResult, String> {
        execute_shell_with_sandbox(
            call,
            self.background.as_ref(),
            working_directory,
            cancel_source,
            self.foreground_timeout_seconds,
            cfg!(windows),
            |cmd, cwd, roots, env| {
                sandbox_shell_args_with(launcher(), cmd, cwd, roots, env, attachments)
            },
        )
    }
}
pub fn execute_unbound_shell(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires injected process control",
        call.tool_name
    ))
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor = ToolDescriptor {
        name: "shell".into(),
        description: "Run a shell command".into(),
        input_schema: serde_json::from_str(
            r###"{
  "type": "object",
  "properties": {
    "command": {
      "type": "string",
      "description": "Shell command"
    },
    "background": {
      "type": "boolean",
      "description": "Run the command in the background for heavy/long tasks",
      "default": false
    }
  },
  "required": [
    "command"
  ],
  "additionalProperties": false
}"###,
        )
        .expect("Invalid built-in input_schema"),
        policy: serde_json::from_str(
            r###"{
  "allowed_modes": [
    "agent",
    "swarm"
  ],
  "scheduling": "serial",
  "stream_phase": "inline",
  "background_capable": true,
  "read_only": false,
  "allowed_roles": [
    "implement",
    "verify",
    "merge"
  ]
}"###,
        )
        .expect("Invalid built-in policy"),
        category: "process".into(),
        result_kind: "process".into(),
        nonblank_arguments: vec!["command".into()],
        ..Default::default()
    };
    RegisteredTool::new(
        descriptor,
        ToolHandler::sync(execute_unbound_shell),
        assess_permission,
    )
});
