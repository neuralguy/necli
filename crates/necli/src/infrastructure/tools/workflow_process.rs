//! Run the approved native workflow snapshot in its own owned process.
use super::{
    shell_process::{close_windows_job, exit_code, spawn_owned, terminate_process_tree, Job},
    workflow::WorkflowRun,
};
use crate::{
    infrastructure::persistence::workflows::WorkflowSource,
    workflow::{wire, Value as WireValue},
};
use futures::{stream::FuturesUnordered, StreamExt};
use serde_json::{Number, Value};
use std::{
    collections::HashMap,
    env,
    ffi::{OsStr, OsString},
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
    process::{Child, Command, ExitStatus, Stdio},
    time::Duration,
};
use subtle::ConstantTimeEq;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{TcpListener, TcpStream},
    time::{sleep, timeout},
};

const SDK: &str = include_str!("../../workflow.rs");
const REQUIRE_RUSTC: &str = "Building a .rs workflow requires rustc on PATH (or an absolute NECLI_RUSTC); use a prebuilt .workflow to run without a compiler";
const ENTRY: &str = r#"
extern crate self as necli;
#[path = "sdk.rs"] pub mod workflow;
#[path = "definition.rs"] mod definition;

fn main() -> std::process::ExitCode {
    match workflow::run_definition(definition::run) {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            std::process::ExitCode::FAILURE
        }
    }
}
"#;

fn basic_environment() -> HashMap<OsString, OsString> {
    env::vars_os()
        .filter(|(k, _)| {
            matches!(
                k.to_string_lossy().to_ascii_uppercase().as_str(),
                "PATH"
                    | "SYSTEMROOT"
                    | "WINDIR"
                    | "COMSPEC"
                    | "TEMP"
                    | "TMP"
                    | "TMPDIR"
                    | "LANG"
                    | "LC_ALL"
                    | "LC_CTYPE"
                    | "TZ"
            )
        })
        .collect()
}

fn compiler_environment() -> HashMap<OsString, OsString> {
    let mut result = basic_environment();
    // Rustup can use a locally installed toolchain but may not install one
    // on demand when running the approved workflow from a directory override.
    result.insert("RUSTUP_AUTO_INSTALL".into(), "0".into());
    // rustup can be used to select the installed compiler. Do not copy model
    // credentials, process hooks, Cargo build flags or loader overrides.
    for name in [
        "HOME",
        "USERPROFILE",
        "CARGO_HOME",
        "RUSTUP_HOME",
        "RUSTUP_TOOLCHAIN",
    ] {
        if let Some(value) = env::var_os(name) {
            result.insert(name.into(), value);
        }
    }
    if let Some(path) = env::var_os("PATH") {
        if let Ok(absolute) = env::join_paths(env::split_paths(&path).filter(|p| p.is_absolute())) {
            result.insert("PATH".into(), absolute);
        }
    }
    result
}

fn compiler() -> Result<PathBuf, String> {
    if let Some(override_path) = env::var_os("NECLI_RUSTC") {
        let path = PathBuf::from(override_path);
        if path.is_absolute() && path.is_file() {
            return Ok(path);
        }
        return Err("NECLI_RUSTC must be an absolute path to the Rust compiler".into());
    }
    let path = env::var_os("PATH").ok_or(REQUIRE_RUSTC)?;
    let name = format!("rustc{}", env::consts::EXE_SUFFIX);
    env::split_paths(&path)
        .filter(|p| p.is_absolute())
        .map(|p| p.join(&name))
        .find(|p| p.is_file())
        .ok_or_else(|| REQUIRE_RUSTC.into())
}

/// Check explicitly identifiable entropy sources in Rust source, not strings
/// containing worker prompts. This is a lint for trusted source, not a sandbox;
/// cached runs rely on deterministic behavior even in prebuilt executables.
fn check_determinism(source: &str) -> Result<(), String> {
    use syn::{
        visit::{self, Visit},
        Ident, Lit, UseTree,
    };
    let Ok(file) = syn::parse_file(source) else {
        return Ok(()); // rustc provides the source diagnostic.
    };
    #[derive(Default)]
    struct Entropy(Option<String>);
    impl Entropy {
        fn symbol(&mut self, ident: &Ident) {
            let name = ident.to_string();
            if matches!(
                name.as_str(),
                "rand" | "getrandom" | "getentropy" | "urandom" | "RandomState"
            ) {
                self.0.get_or_insert(name);
            }
        }
        fn literal(&mut self, literal: &Lit) {
            let path = match literal {
                Lit::Str(s) => Some(s.value()),
                Lit::ByteStr(s) => String::from_utf8(s.value()).ok(),
                _ => None,
            };
            if let Some(path) =
                path.filter(|s| matches!(s.as_str(), "/dev/random" | "/dev/urandom"))
            {
                self.0.get_or_insert(path);
            }
        }
        fn tokens(&mut self, tokens: proc_macro2::TokenStream) {
            for token in tokens {
                match token {
                    proc_macro2::TokenTree::Group(g) => self.tokens(g.stream()),
                    proc_macro2::TokenTree::Ident(ident) => self.symbol(&ident),
                    proc_macro2::TokenTree::Literal(lit) => {
                        if let Ok(value) = syn::parse2::<Lit>(proc_macro2::TokenStream::from(
                            proc_macro2::TokenTree::Literal(lit),
                        )) {
                            self.literal(&value);
                        }
                    }
                    _ => {}
                }
            }
        }
    }
    impl<'ast> Visit<'ast> for Entropy {
        fn visit_use_tree(&mut self, tree: &'ast UseTree) {
            match tree {
                UseTree::Path(p) => self.symbol(&p.ident),
                UseTree::Name(p) => self.symbol(&p.ident),
                UseTree::Rename(p) => self.symbol(&p.ident),
                _ => {}
            }
            visit::visit_use_tree(self, tree);
        }
        fn visit_path(&mut self, path: &'ast syn::Path) {
            for s in &path.segments {
                self.symbol(&s.ident);
            }
            visit::visit_path(self, path);
        }
        fn visit_lit(&mut self, value: &'ast Lit) {
            self.literal(value);
        }
        fn visit_macro(&mut self, node: &'ast syn::Macro) {
            self.tokens(node.tokens.clone());
            visit::visit_macro(self, node);
        }
    }
    let mut entropy = Entropy::default();
    entropy.visit_file(&file);
    match entropy.0 {
        Some(name) => Err(format!(
            "Workflow scripts must be deterministic: {name} is not allowed"
        )),
        None => Ok(()),
    }
}

struct OwnedChild {
    child: Child,
    job: Job,
}
impl OwnedChild {
    fn start(command: &mut Command) -> io::Result<Self> {
        let (child, job) = spawn_owned(command)?;
        Ok(Self { child, job })
    }
    async fn wait(&mut self) -> io::Result<ExitStatus> {
        loop {
            if let Some(status) = self.child.try_wait()? {
                return Ok(status);
            }
            sleep(Duration::from_millis(10)).await;
        }
    }
}
impl Drop for OwnedChild {
    fn drop(&mut self) {
        if terminate_process_tree(&mut self.child, &self.job, true).is_err() {
            let _ = self.child.kill();
        }
        let _ = self.child.wait();
        close_windows_job(&mut self.job);
    }
}

fn stdout(directory: &Path) -> io::Result<File> {
    File::options()
        .create(true)
        .append(true)
        .open(directory.join("stdout.log"))
}
fn stderr(directory: &Path) -> io::Result<File> {
    File::options()
        .create(true)
        .append(true)
        .open(directory.join("stderr.log"))
}

fn native_image(bytes: &[u8]) -> bool {
    #[cfg(target_os = "windows")]
    return bytes.starts_with(b"MZ");
    #[cfg(target_vendor = "apple")]
    return bytes.get(..4).is_some_and(|header| {
        matches!(
            header,
            [0xce, 0xfa, 0xed, 0xfe]
                | [0xcf, 0xfa, 0xed, 0xfe]
                | [0xfe, 0xed, 0xfa, 0xce]
                | [0xfe, 0xed, 0xfa, 0xcf]
                | [0xca, 0xfe, 0xba, 0xbe]
                | [0xca, 0xfe, 0xba, 0xbf]
        )
    });
    #[cfg(not(any(target_os = "windows", target_vendor = "apple")))]
    return bytes.starts_with(b"\x7fELF");
}

/// Materialize exactly the approved bytes. Compiler and workflow both are
/// owned children, so cancellation and the wall-clock budget cover them too.
async fn stage(source: &WorkflowSource, staging: &Path, log: &Path) -> Result<PathBuf, String> {
    let binary = staging.join(format!("workflow{}", env::consts::EXE_SUFFIX));
    if source.filename.extension() == Some(OsStr::new("workflow")) {
        if !native_image(&source.content) {
            return Err(
                "Expected a native executable for .workflow; scripts and shims are not accepted"
                    .into(),
            );
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o700)
                .open(&binary)
                .and_then(|mut file| file.write_all(&source.content))
                .map_err(|e| e.to_string())?;
        }
        #[cfg(not(unix))]
        fs::write(&binary, &source.content).map_err(|e| e.to_string())?;
        return Ok(binary);
    }
    if source.filename.extension() != Some(OsStr::new("rs")) {
        return Err("Expected a Rust .rs workflow or a prebuilt .workflow".into());
    }
    let definition =
        std::str::from_utf8(&source.content).map_err(|_| "Rust workflow source must be UTF-8")?;
    check_determinism(definition)?;
    fs::write(staging.join("definition.rs"), definition).map_err(|e| e.to_string())?;
    fs::write(staging.join("sdk.rs"), SDK).map_err(|e| e.to_string())?;
    fs::write(staging.join("main.rs"), ENTRY).map_err(|e| e.to_string())?;
    let staging_label = staging.to_string_lossy();
    let source_label = source
        .filename
        .parent()
        .unwrap_or(&source.project)
        .to_string_lossy();
    let mut command = Command::new(compiler()?);
    command
        .args([
            "--edition=2021",
            "--crate-name",
            "necli_user_workflow",
            "main.rs",
            "-Awarnings",
        ])
        .arg("--remap-path-prefix")
        .arg(format!("{staging_label}={source_label}"))
        .arg("-o")
        .arg(&binary)
        .current_dir(staging)
        .env_clear()
        .envs(compiler_environment())
        .stdin(Stdio::null())
        .stdout(stdout(log).map_err(|e| e.to_string())?)
        .stderr(stderr(log).map_err(|e| e.to_string())?);
    let status = OwnedChild::start(&mut command)
        .map_err(|e| format!("Cannot start Rust workflow compiler: {e}"))?
        .wait()
        .await
        .map_err(|e| e.to_string())?;
    if !status.success() {
        return Err(format!("Rust workflow compilation failed (exit {}); define pub fn run(workflow: &Workflow) -> Result<Completion, WorkflowError>; see stderr.log", exit_code(status)));
    }
    Ok(binary)
}

async fn authenticate(socket: TcpStream, token: &[u8]) -> Option<BufReader<TcpStream>> {
    let mut reader = BufReader::new(socket);
    let mut id = vec![];
    timeout(
        Duration::from_secs(5),
        (&mut reader).take(100).read_until(b'\n', &mut id),
    )
    .await
    .ok()?
    .ok()?;
    let id = id.strip_suffix(b"\n")?;
    let split = id.iter().position(|&b| b == b' ')?;
    let (identity, version) = id.split_at(split);
    (bool::from(identity.ct_eq(token)) && &version[1..] == wire::VERSION).then_some(reader)
}
async fn connected(listener: TcpListener, token: &[u8]) -> io::Result<BufReader<TcpStream>> {
    let mut candidates = FuturesUnordered::new();
    loop {
        tokio::select! {
            accepted=listener.accept()=>if candidates.len() < 32 {
                candidates.push(authenticate(accepted?.0,token));
            },
            answer=candidates.next(),if !candidates.is_empty()=>if let Some(Some(socket))=answer{return Ok(socket)},
        }
    }
}
fn from_wire(value: WireValue) -> Result<Value, String> {
    Ok(match value {
        WireValue::Null => Value::Null,
        WireValue::Bool(b) => Value::Bool(b),
        WireValue::String(s) => Value::String(s),
        WireValue::Number(n) => Value::Number(
            n.parse::<Number>()
                .map_err(|_| "Invalid JSON number in workflow value")?,
        ),
        WireValue::Array(a) => {
            Value::Array(a.into_iter().map(from_wire).collect::<Result<_, _>>()?)
        }
        WireValue::Object(o) => Value::Object(
            o.into_iter()
                .map(|(k, v)| Ok((k, from_wire(v)?)))
                .collect::<Result<_, String>>()?,
        ),
    })
}
fn to_wire(value: Value) -> WireValue {
    match value {
        Value::Null => WireValue::Null,
        Value::Bool(b) => WireValue::Bool(b),
        Value::String(s) => WireValue::String(s),
        Value::Number(n) => WireValue::Number(n.to_string()),
        Value::Array(a) => WireValue::Array(a.into_iter().map(to_wire).collect()),
        Value::Object(o) => {
            WireValue::Object(o.into_iter().map(|(k, v)| (k, to_wire(v))).collect())
        }
    }
}

async fn channel(run: &mut WorkflowRun, mut reader: BufReader<TcpStream>) -> io::Result<()> {
    loop {
        let mut length = [0; 4];
        if reader.read(&mut length[..1]).await? == 0 {
            return Ok(());
        }
        reader.read_exact(&mut length[1..]).await?;
        let mut bytes = vec![0; wire::frame_size(length)?];
        reader.read_exact(&mut bytes).await?;
        let request = wire::decode(&bytes)
            .map_err(|e| e.to_string())
            .and_then(from_wire);
        let reply = match request {
            Ok(request) => run.dispatch(request).await,
            Err(error) => Err(error),
        };
        let reply = match reply {
            Ok(value) => WireValue::object([("value", to_wire(value))]),
            Err(error) => WireValue::object([("error", error.into())]),
        };
        let data = wire::encode(&reply)?;
        let writer = reader.get_mut();
        writer.write_u32_le(data.len() as u32).await?;
        writer.write_all(&data).await?;
        writer.flush().await?;
    }
}
fn communication(error: io::Error) -> String {
    format!("Workflow communication failed: {error}")
}

fn finish(status: ExitStatus, connected: bool) -> Result<(), String> {
    if !connected {
        return Err(format!(
            "Native workflow did not connect with the current SDK (exit {}); see stderr.log",
            exit_code(status)
        ));
    }
    if !status.success() {
        return Err(format!(
            "Native workflow exited with code {}; see stderr.log",
            exit_code(status)
        ));
    }
    Ok(())
}

pub async fn run_native(
    source: &WorkflowSource,
    directory: &Path,
    run: &mut WorkflowRun,
) -> Result<(), String> {
    stdout(directory).map_err(|e| e.to_string())?;
    stderr(directory).map_err(|e| e.to_string())?;
    let working = tempfile::Builder::new()
        .prefix("native-")
        .tempdir_in(directory)
        .map_err(|e| e.to_string())?;
    let binary = stage(source, working.path(), directory).await?;
    let token = rand::random::<[u8; 32]>()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let listener = TcpListener::bind(("127.0.0.1", 0))
        .await
        .map_err(communication)?;
    let port = listener.local_addr().map_err(communication)?.port();
    let mut command = Command::new(binary);
    command
        .arg(port.to_string())
        .current_dir(&source.project)
        .env_clear()
        .envs(basic_environment())
        .env("NECLI_WORKFLOW_SOURCE", &source.filename)
        .stdin(Stdio::piped())
        .stdout(stdout(directory).map_err(|e| e.to_string())?)
        .stderr(stderr(directory).map_err(|e| e.to_string())?);
    let mut process = OwnedChild::start(&mut command)
        .map_err(|e| format!("Cannot start native workflow: {e}"))?;
    let mut input = process
        .child
        .stdin
        .take()
        .ok_or("Missing workflow child stdin")?;
    writeln!(input, "{token}").map_err(|e| e.to_string())?;
    drop(input);
    let socket = tokio::select! {
        result=connected(listener,token.as_bytes())=>result.map_err(communication)?,
        status=process.wait()=>return finish(status.map_err(communication)?,false),
    };
    let status = tokio::select! {
        result=channel(run,socket)=>{
            result.map_err(communication)?;
            process.wait().await
        }
        status=process.wait()=>status,
    };
    finish(status.map_err(communication)?, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn native_entropy_lint_targets_code_not_prompts() {
        assert!(
            check_determinism(r#"fn f() { let _ = "Review rand::Rng documentation"; }"#).is_ok()
        );
        for source in [
            "use rand::{Rng as R, rng as x};",
            "use my_platform::getrandom as entropy;",
            r#"fn f() { let _ = std::fs::read("/dev/urandom"); }"#,
            r#"const A: &str = include_str!(r"/dev/random");"#,
        ] {
            assert!(check_determinism(source)
                .unwrap_err()
                .contains("must be deterministic"));
        }
    }
}
