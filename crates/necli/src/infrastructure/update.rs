mod binary;
use super::persistence::atomic::atomic_write_json;
use crate::core::{
    model_mapper::truthy,
    models::{primitives::JsonMap, update::UpdateInfo},
    ports::{diagnostics::DiagnosticSink, settings::SettingsPort, update::UpdateService},
};
use serde_json::{json, Value};
use std::{
    io::{self, Read},
    path::PathBuf,
    process::{Command, Stdio},
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use wait_timeout::ChildExt;
pub struct RepositoryUpdateService {
    pub repo_dir: PathBuf,
    pub state_file: PathBuf,
    pub settings: Arc<dyn SettingsPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
}
#[derive(Default, Clone, Debug, PartialEq)]
pub struct CommandResult {
    pub returncode: i32,
    pub stdout: String,
    pub stderr: String,
}
fn time() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn read_output(mut reader: impl Read) -> io::Result<String> {
    let mut data = Vec::new();
    reader.read_to_end(&mut data)?;
    Ok(String::from_utf8_lossy(&data)
        .replace("\r\n", "\n")
        .replace('\r', "\n"))
}
fn command_error(err: io::Error) -> CommandResult {
    CommandResult {
        returncode: -1,
        stderr: err.to_string(),
        ..Default::default()
    }
}
impl RepositoryUpdateService {
    fn run(&self, program: &str, args: &[&str], timeout: u64) -> io::Result<CommandResult> {
        let mut child = Command::new(program)
            .args(args)
            .current_dir(&self.repo_dir)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()?;
        let out = child.stdout.take().unwrap();
        let err = child.stderr.take().unwrap();
        let stdout = std::thread::spawn(move || read_output(out));
        let stderr = std::thread::spawn(move || read_output(err));
        let status = match child.wait_timeout(Duration::from_secs(timeout)) {
            Ok(Some(status)) => status,
            outcome => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(outcome.err().unwrap_or_else(|| {
                    io::Error::new(
                        io::ErrorKind::TimedOut,
                        format!("{program} exceeded {timeout} seconds"),
                    )
                }));
            }
        };
        let collect = |task: std::thread::JoinHandle<io::Result<String>>| {
            task.join()
                .map_err(|_| io::Error::other("command output reader failed"))?
        };
        Ok(CommandResult {
            returncode: status.code().unwrap_or(-1),
            stdout: collect(stdout)?,
            stderr: collect(stderr)?,
        })
    }
    pub fn git(&self, args: &[&str], timeout: u64) -> io::Result<CommandResult> {
        self.run("git", args, timeout)
    }
    fn diagnose(&self, event: &str, error: Option<(&str, String)>) {
        let mut fields = JsonMap::new();
        if let Some((kind, err)) = error {
            fields.insert("error_type".into(), json!(kind));
            fields.insert("error".into(), json!(err));
        }
        self.diagnostics
            .record("warning", event, "Repository update state error", &fields)
    }
    fn load_state(&self) -> JsonMap {
        if !self.state_file.exists() {
            return JsonMap::new();
        }
        match std::fs::read_to_string(&self.state_file) {
            Err(err) => self.diagnose(
                "repository.update.state_read_failed",
                Some((
                    if err.kind() == io::ErrorKind::InvalidData {
                        "UnicodeDecodeError"
                    } else {
                        "OSError"
                    },
                    err.to_string(),
                )),
            ),
            Ok(s) => match serde_json::from_str(&s) {
                Ok(Value::Object(state)) => return state,
                Ok(_) => self.diagnose("repository.update.state_invalid", None),
                Err(err) => self.diagnose(
                    "repository.update.state_read_failed",
                    Some(("JSONDecodeError", err.to_string())),
                ),
            },
        }
        JsonMap::new()
    }
    fn save_state(&self, state: &JsonMap) {
        if let Err(err) = atomic_write_json(&self.state_file, state) {
            self.diagnose(
                "repository.update.state_write_failed",
                Some(("OSError", err.to_string())),
            )
        }
    }
    fn record_check(&self, state: &mut JsonMap) {
        state.insert("last_check".into(), json!(time()));
        self.save_state(state)
    }
    fn due(&self) -> Option<JsonMap> {
        if !truthy(&self.settings.get("update_check_enabled", json!(true))) {
            return None;
        }
        let state = self.load_state();
        let last = state
            .get("last_check")
            .and_then(Value::as_f64)
            .unwrap_or_default();
        (time() - last >= Duration::from_hours(6).as_secs_f64()).then_some(state)
    }
    pub fn check_with(&self, mut git: impl FnMut(&[&str]) -> CommandResult) -> UpdateInfo {
        let mut info = UpdateInfo::default();
        let Some(mut state) = self.due() else {
            return info;
        };
        let probe = git(&["rev-parse", "--is-inside-work-tree"]);
        if probe.returncode != 0 || probe.stdout.trim() != "true" {
            self.record_check(&mut state);
            return info;
        }
        let remote = git(&["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"]);
        info.branch = remote
            .stdout
            .trim()
            .strip_prefix("origin/")
            .filter(|s| remote.returncode == 0 && !s.is_empty() && !s.starts_with('-'))
            .unwrap_or("main")
            .to_owned();
        if git(&["fetch", "origin", &info.branch]).returncode != 0 {
            self.record_check(&mut state);
            return info;
        }
        let head = git(&["rev-parse", "HEAD"]);
        let remote_ref = format!("origin/{}", info.branch);
        let remote = git(&["rev-parse", "--verify", &format!("{remote_ref}^{{commit}}")]);
        self.record_check(&mut state);
        if head.returncode != 0 || remote.returncode != 0 {
            return info;
        }
        let head = head.stdout.trim();
        info.remote_sha = remote.stdout.trim().to_owned();
        if head.is_empty() || info.remote_sha.is_empty() || head == info.remote_sha {
            return info;
        }
        if git(&["merge-base", "--is-ancestor", "HEAD", &remote_ref]).returncode != 0 {
            return info;
        }
        info.available = true;
        let log = git(&[
            "log",
            "--oneline",
            "-n",
            "5",
            &format!("HEAD..{remote_ref}"),
        ]);
        if log.returncode == 0 {
            info.commits = log
                .stdout
                .lines()
                .filter(|s| !s.trim().is_empty())
                .map(str::to_owned)
                .collect()
        }
        info
    }
    pub fn apply_update_with(
        &self,
        branch: &str,
        mut run: impl FnMut(&str, &[&str], u64) -> io::Result<CommandResult>,
    ) -> (bool, String) {
        let status = run("git", &["status", "--porcelain"], 20).unwrap_or_else(command_error);
        if status.returncode != 0 {
            return (
                false,
                status
                    .stderr
                    .trim()
                    .lines()
                    .last()
                    .unwrap_or("Could not inspect the working tree")
                    .into(),
            );
        }
        if !status.stdout.trim().is_empty() {
            return (false, "dirty".into());
        }
        if branch.starts_with('-') || branch.is_empty() {
            return (false, "Repository update failed".into());
        }
        let pull =
            run("git", &["pull", "--ff-only", "origin", branch], 120).unwrap_or_else(command_error);
        if pull.returncode != 0 {
            return (
                false,
                pull.stderr
                    .trim()
                    .lines()
                    .last()
                    .or_else(|| pull.stdout.trim().lines().last())
                    .unwrap_or("Repository update failed")
                    .into(),
            );
        }
        // The native executable must be rebuilt after a fast-forward. This builds
        // the checkout only; it never replaces a global or currently running binary.
        match run("cargo", &["build", "--locked", "--release", "--quiet"], 600) {
            Ok(result) if result.returncode == 0 => (true, String::new()),
            Ok(_) => (true, "sync_failed".into()),
            Err(err) => {
                self.diagnose(
                    "repository.update.dependency_sync_failed",
                    Some((
                        if err.kind() == io::ErrorKind::TimedOut {
                            "TimeoutExpired"
                        } else {
                            "OSError"
                        },
                        err.to_string(),
                    )),
                );
                (true, "sync_failed".into())
            }
        }
    }
}
impl UpdateService for RepositoryUpdateService {
    fn check(&self) -> UpdateInfo {
        if super::persistence::settings_store::developer_checkout_dir().is_some() {
            return self.check_with(|args| self.git(args, 20).unwrap_or_else(command_error));
        }
        let Some(mut state) = self.due() else {
            return UpdateInfo::default();
        };
        let result = binary::check();
        self.record_check(&mut state);
        result.unwrap_or_else(|error| {
            log::warn!("Release check failed: {error}");
            UpdateInfo::default()
        })
    }
    fn should_prompt(&self, info: &UpdateInfo) -> bool {
        info.available
            && self
                .load_state()
                .get("offered_sha")
                .and_then(Value::as_str)
                .unwrap_or_default()
                != info.remote_sha
    }
    fn mark_skipped_until_next(&self, remote_sha: &str) {
        let mut state = self.load_state();
        state.insert("offered_sha".into(), json!(remote_sha));
        self.save_state(&state)
    }
    fn apply_update(&self, branch: &str) -> (bool, String) {
        if super::persistence::settings_store::developer_checkout_dir().is_none() {
            return match binary::install(branch) {
                Ok(()) => (true, String::new()),
                Err(error) => (false, error.to_string()),
            };
        }
        self.apply_update_with(branch, |program, args, timeout| {
            self.run(program, args, timeout)
        })
    }
}
