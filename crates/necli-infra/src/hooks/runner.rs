use super::{
    config::load_hooks,
    matcher::{if_matches, matcher_matches},
    schema::{HookOutcome, HookSpec},
};
use crate::{
    core::{
        model_mapper::{json_dumps, value_text},
        models::primitives::JsonMap,
    },
    infrastructure::{
        configuration::paths::BASE_DIR,
        shell_process::{
            capture_until, decode_text, exit_code, shell_command, shell_process_args_for,
            shell_utf8_env_for,
        },
    },
};
use regex::Regex;
use serde_json::Value;
use std::{
    env,
    io::{self, Write},
    path::Path,
    process::Stdio,
    sync::LazyLock,
    thread,
    time::Duration,
};
use wait_timeout::ChildExt;

pub const MAX_OUTPUT_CHARS: usize = 50_000;
pub type HookResult = (i32, String, String);
pub fn command_spec(
    spec: &HookSpec,
    event: &str,
    windows: bool,
) -> (Vec<String>, bool, std::collections::HashMap<String, String>) {
    let (args, shell) = shell_process_args_for(&spec.command, windows);
    let mut environment = shell_utf8_env_for(
        env::vars_os()
            .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
            .collect(),
        windows,
    );
    environment.insert("NECLI_HOOK_EVENT".to_string(), event.to_owned());
    (args, shell, environment)
}
fn command(spec: &HookSpec, working_dir: Option<&Path>, event: &str) -> std::process::Command {
    let mut cmd = shell_command(&spec.command);
    let (_, _, environment) = command_spec(spec, event, cfg!(windows));
    cmd.current_dir(working_dir.unwrap_or(&BASE_DIR))
        .envs(environment);
    cmd
}
fn duration(seconds: f64) -> Duration {
    Duration::try_from_secs_f64(seconds).unwrap_or(Duration::from_secs(30))
}
fn bounded(text: &str) -> String {
    text.chars().take(MAX_OUTPUT_CHARS).collect()
}
pub fn _run_command_hook(
    spec: &HookSpec,
    payload_json: &str,
    working_dir: Option<&Path>,
    event: &str,
) -> HookResult {
    run_command_until(spec, payload_json, working_dir, event, None)
}

fn run_command_until(
    spec: &HookSpec,
    payload_json: &str,
    working_dir: Option<&Path>,
    event: &str,
    cancelled: Option<&(dyn Fn() -> bool + Send + Sync)>,
) -> HookResult {
    let mut cmd = command(spec, working_dir, event);
    match capture_until(
        &mut cmd,
        Some(payload_json.as_bytes().to_vec()),
        duration(spec.timeout),
        cancelled,
    ) {
        Ok(output) => (
            exit_code(output.status),
            bounded(&decode_text(&output.stdout)),
            bounded(&decode_text(&output.stderr)),
        ),
        Err(e) if e.kind() == io::ErrorKind::TimedOut => {
            log::warn!(
                "Hook command timed out after {:?}s: {}",
                spec.timeout,
                spec.command.chars().take(80).collect::<String>()
            );
            (
                124,
                String::new(),
                format!("Hook timed out after {:?}s", spec.timeout),
            )
        }
        Err(e) => {
            log::warn!("Hook command failed: {e}");
            let class = match e.kind() {
                io::ErrorKind::NotFound => "FileNotFoundError",
                io::ErrorKind::PermissionDenied => "PermissionError",
                _ => "OSError",
            };
            (1, String::new(), format!("{class}: {e}"))
        }
    }
}
fn expandvars(value: &str) -> String {
    static VAR: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\$(?:([a-zA-Z0-9_]+)|\{([^}]*)\})").unwrap());
    let lookup = |m: &regex::Captures<'_>| {
        env::var(m.get(1).or_else(|| m.get(2)).unwrap().as_str())
            .unwrap_or_else(|_| m[0].to_owned())
    };
    let result = VAR.replace_all(value, lookup).into_owned();
    #[cfg(windows)]
    {
        static WINVAR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"%([^%]+)%").unwrap());
        return WINVAR.replace_all(&result, lookup).into_owned();
    }
    #[cfg(not(windows))]
    result
}
pub fn _run_http_hook(spec: &HookSpec, payload_json: &str) -> HookResult {
    fn send(spec: &HookSpec, payload_json: &str) -> Result<HookResult, reqwest::Error> {
        let client = reqwest::blocking::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(duration(spec.timeout))
            .build()?;
        let mut req = client.post(&spec.url);
        if !spec
            .headers
            .keys()
            .any(|k| k.eq_ignore_ascii_case("content-type"))
        {
            req = req.header("Content-Type", "application/json");
        }
        for (k, v) in &spec.headers {
            req = req.header(k, expandvars(v));
        }
        let response = req.body(payload_json.to_owned()).send()?;
        let status = response.status();
        let body = bounded(&response.text()?);
        Ok(if status.is_success() {
            (0, body, String::new())
        } else {
            (1, body, format!("HTTP {}", status.as_u16()))
        })
    }
    let outcome = if tokio::runtime::Handle::try_current().is_ok() {
        thread::scope(|s| s.spawn(|| send(spec, payload_json)).join().unwrap())
    } else {
        send(spec, payload_json)
    };
    outcome.unwrap_or_else(|e| {
        log::warn!("Hook HTTP request failed: {e}");
        (1, String::new(), format!("RequestError: {e}"))
    })
}
pub fn _apply_output(code: i32, stdout: &str, stderr: &str, outcome: &mut HookOutcome) {
    let text = stdout.trim();
    if let Some(parsed) = text
        .starts_with('{')
        .then(|| serde_json::from_str::<Value>(text).ok())
        .flatten()
        .filter(Value::is_object)
    {
        if parsed["decision"]
            .as_str()
            .is_some_and(|s| s.eq_ignore_ascii_case("block"))
        {
            outcome.blocked = true;
            let reason = parsed.get("reason").map(value_text).unwrap_or_default();
            if !reason.trim().is_empty() {
                outcome.block_reason = reason.trim().to_owned()
            }
        }
        if parsed["continue"] == false {
            outcome.stop = true;
        }
        let push = |values: &mut Vec<String>, item: &Value| {
            if let Some(s) = item.as_str().map(str::trim).filter(|s| !s.is_empty()) {
                values.push(s.to_string())
            }
        };
        push(&mut outcome.system_messages, &parsed["systemMessage"]);
        push(
            &mut outcome.additional_context,
            &parsed["additionalContext"],
        );
        push(
            &mut outcome.additional_context,
            &parsed["hookSpecificOutput"]["additionalContext"],
        );
        return;
    }
    match code {
        2 => {
            outcome.blocked = true;
            let reason = if stderr.trim().is_empty() {
                text
            } else {
                stderr.trim()
            };
            if !reason.is_empty() {
                outcome.block_reason = reason.to_string();
            }
        }
        0 => {
            if !text.is_empty() {
                outcome.additional_context.push(text.to_string())
            }
        }
        _ => {
            if !stderr.trim().is_empty() {
                outcome
                    .system_messages
                    .push(format!("Hook error: {}", stderr.trim()))
            }
        }
    }
}
pub fn run_hooks(
    event: &str,
    payload: Option<&JsonMap>,
    working_dir: Option<&Path>,
) -> HookOutcome {
    run_hooks_until(event, payload, working_dir, None)
}

pub(super) fn run_hooks_until(
    event: &str,
    payload: Option<&JsonMap>,
    working_dir: Option<&Path>,
    cancelled: Option<&(dyn Fn() -> bool + Send + Sync)>,
) -> HookOutcome {
    let mut outcome = HookOutcome::default();
    let config = match load_hooks() {
        Ok(c) => c,
        Err(e) => {
            log::warn!("Hook configuration loading failed: {e}");
            return outcome;
        }
    };
    let Some(matchers) = config.get(event) else {
        return outcome;
    };
    let mut payload = payload.cloned().unwrap_or_default();
    payload.entry("event").or_insert_with(|| Value::from(event));
    let tool = payload.get("tool_name").map(value_text).unwrap_or_default();
    let input = payload.get("tool_input").and_then(Value::as_object);
    let serialized = json_dumps(&Value::Object(payload.clone()), false);
    for matcher in matchers {
        if !matcher_matches(&matcher.matcher, &tool) {
            continue;
        }
        for spec in &matcher.hooks {
            if cancelled.is_some_and(|check| check()) {
                outcome.stop = true;
                return outcome;
            }
            if let Err(e) = spec.validate() {
                log::warn!("Invalid hook specification skipped: {e}");
                continue;
            }
            if !if_matches(spec.if_.as_deref(), &tool, input) {
                continue;
            }
            if spec.is_async {
                _spawn_async(spec, &serialized, working_dir, event);
                continue;
            }
            let (code, stdout, stderr) = if spec.r#type == "http" {
                if let Some(check) = cancelled {
                    let (send, receive) = std::sync::mpsc::channel();
                    let spec = spec.clone();
                    let input = serialized.clone();
                    thread::spawn(move || {
                        let _ = send.send(_run_http_hook(&spec, &input));
                    });
                    loop {
                        match receive.recv_timeout(Duration::from_millis(20)) {
                            Ok(output) => break output,
                            Err(std::sync::mpsc::RecvTimeoutError::Timeout) if !check() => continue,
                            Err(_) => {
                                outcome.stop = true;
                                return outcome;
                            }
                        }
                    }
                } else {
                    _run_http_hook(spec, &serialized)
                }
            } else {
                run_command_until(spec, &serialized, working_dir, event, cancelled)
            };
            if cancelled.is_some_and(|check| check()) {
                outcome.stop = true;
                return outcome;
            }
            _apply_output(code, &stdout, &stderr, &mut outcome);
            if outcome.blocked {
                log::info!(
                    "Hook blocked event={event} tool={tool}: {}",
                    outcome.block_reason.chars().take(120).collect::<String>()
                );
                return outcome;
            }
        }
    }
    outcome
}
pub fn _spawn_async(spec: &HookSpec, payload_json: &str, working_dir: Option<&Path>, event: &str) {
    let spec = spec.clone();
    let payload = payload_json.to_string();
    let cwd = working_dir.map(Path::to_owned);
    let event = event.to_string();
    thread::spawn(move || {
        if spec.r#type == "http" {
            _run_http_hook(&spec, &payload);
            return;
        }
        let run = || -> io::Result<()> {
            let mut child = command(&spec, cwd.as_deref(), &event)
                .stdin(Stdio::piped())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()?;
            let mut stdin = child.stdin.take().unwrap();
            thread::spawn(move || {
                let _ = stdin.write_all(payload.as_bytes());
            });
            if child.wait_timeout(Duration::from_secs(30))?.is_none() {
                let _ = child.kill();
                let _ = child.wait();
                log::warn!("Asynchronous command hook timed out");
            }
            Ok(())
        };
        if let Err(e) = run() {
            log::warn!("Asynchronous command hook failed: {e}")
        }
    });
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parsed_output_takes_priority_over_code() {
        let mut out = HookOutcome::default();
        _apply_output(
            2,
            r#"{"continue":false,"systemMessage":" message ","additionalContext":"one","hookSpecificOutput":{"additionalContext":"two"}}"#,
            "ignore",
            &mut out,
        );
        assert!(out.stop);
        assert!(!out.blocked);
        assert_eq!(out.context_text(), "one\ntwo");
        assert_eq!(out.system_messages, ["message"]);
        _apply_output(2, "text", " block reason ", &mut out);
        assert_eq!(out.block_reason, "block reason");
        _apply_output(1, "", "bad", &mut out);
        assert_eq!(out.system_messages.last().unwrap(), "Hook error: bad");
    }
    #[cfg(unix)]
    #[test]
    fn command_roundtrip_utf8() {
        let tmp = tempfile::tempdir().unwrap();
        let spec = HookSpec {
            command: "cat".into(),
            ..Default::default()
        };
        let data = r#"{"text":"café"}"#;
        assert_eq!(
            _run_command_hook(&spec, data, Some(tmp.path()), "test"),
            (0, data.to_owned(), String::new())
        );
    }
}
