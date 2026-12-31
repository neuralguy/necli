use crate::application::diagnostics::NullDiagnosticSink;
use serde_json::{json, Value};

const PROXY_NAMES: &[&str] = &[
    "ALL_PROXY",
    "DDGS_PROXY",
    "FTP_PROXY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "WS_PROXY",
    "WSS_PROXY",
    "all_proxy",
    "ftp_proxy",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "ws_proxy",
    "wss_proxy",
];

pub fn ignore_proxy_environment() {
    for name in PROXY_NAMES {
        std::env::remove_var(name);
    }
}

#[cfg(unix)]
#[allow(unsafe_code)]
fn increase_file_limit() -> std::io::Result<()> {
    let mut limits = libc::rlimit {
        rlim_cur: 0,
        rlim_max: 0,
    };
    // SAFETY: a valid rlimit object lives through both syscalls; the soft
    // limit never exceeds the hard limit returned from this process.
    unsafe {
        if libc::getrlimit(libc::RLIMIT_NOFILE, &mut limits) != 0 {
            return Err(std::io::Error::last_os_error());
        }
        let target = limits.rlim_max.min(8192);
        if limits.rlim_cur < target {
            limits.rlim_cur = target;
            if libc::setrlimit(libc::RLIMIT_NOFILE, &limits) != 0 {
                return Err(std::io::Error::last_os_error());
            }
        }
    }
    Ok(())
}

#[cfg(not(unix))]
fn increase_file_limit() -> std::io::Result<()> {
    Ok(())
}

pub type ProcessCleanup = Box<dyn FnOnce(&NullDiagnosticSink)>;
pub struct ProcessSession(Option<ProcessCleanup>);
impl Drop for ProcessSession {
    fn drop(&mut self) {
        if let Some(cleanup) = self.0.take() {
            cleanup(&NullDiagnosticSink);
        }
    }
}

pub fn initialize_process_with(
    cleanup: Option<ProcessCleanup>,
    increase_limit: Option<fn() -> std::io::Result<()>>,
    setup_logging: impl FnOnce(),
    log_event: impl FnMut(&str, &str, Value),
) -> ProcessSession {
    ignore_proxy_environment();
    start_process(cleanup, increase_limit, setup_logging, log_event)
}

fn start_process(
    cleanup: Option<ProcessCleanup>,
    increase_limit: Option<fn() -> std::io::Result<()>>,
    setup_logging: impl FnOnce(),
    mut log_event: impl FnMut(&str, &str, Value),
) -> ProcessSession {
    setup_logging();
    log_event("info", "application_start", json!({}));
    if let Some(Err(error)) = increase_limit.map(|increase| increase()) {
        log_event(
            "warning",
            "open_file_limit_increase_failed",
            json!({"error":error.to_string()}),
        );
    }
    ProcessSession(cleanup)
}

pub fn initialize_process(cleanup: Option<ProcessCleanup>) -> ProcessSession {
    ignore_proxy_environment();
    start_logging(cleanup)
}

pub fn start_logging(cleanup: Option<ProcessCleanup>) -> ProcessSession {
    use crate::infrastructure::configuration::logger;
    start_process(
        cleanup,
        cfg!(unix).then_some(increase_file_limit),
        logger::setup_logging,
        |level, name, values| {
            if let Some(fields) = values.as_object() {
                logger::_emit_event(&level.to_ascii_uppercase(), name, fields);
            }
        },
    )
}
