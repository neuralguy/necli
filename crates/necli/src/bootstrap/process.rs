use crate::{
    application::diagnostics::NullDiagnosticSink,
    interfaces::cli::ui::terminal_title::reset_terminal_title,
};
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

fn ignore_proxy_environment() {
    for name in PROXY_NAMES {
        std::env::remove_var(name);
    }
}

#[cfg(not(windows))]
pub fn enable_windows_virtual_terminal() {}

#[cfg(windows)]
#[allow(unsafe_code)]
pub fn enable_windows_virtual_terminal() {
    use std::ffi::c_void;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetStdHandle(which: u32) -> *mut c_void;
        fn GetConsoleMode(handle: *mut c_void, mode: *mut u32) -> i32;
        fn SetConsoleMode(handle: *mut c_void, mode: u32) -> i32;
    }
    // SAFETY: standard handles are borrowed, and GetConsoleMode receives a valid pointer.
    unsafe {
        const ENABLE_VIRTUAL_TERMINAL_PROCESSING: u32 = 0x0004;
        for h in [-11i32, -12] {
            let handle = GetStdHandle(h as u32);
            let mut mode = 0;
            if !handle.is_null() && GetConsoleMode(handle, &mut mode) != 0 {
                SetConsoleMode(handle, mode | ENABLE_VIRTUAL_TERMINAL_PROCESSING);
            }
        }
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

/// The startup caller owns terminal restoration for the lifetime of the app.
pub type ProcessCleanup = Box<dyn FnOnce(&NullDiagnosticSink)>;
pub struct ProcessSession(Option<ProcessCleanup>);
impl Drop for ProcessSession {
    fn drop(&mut self) {
        if let Some(cleanup) = self.0.take() {
            cleanup(&NullDiagnosticSink);
        }
    }
}

/// Apply startup before creating a Tokio runtime. A platform without a file
/// limit adapter still gets the same terminal cleanup and diagnostics.
pub fn initialize_process_with(
    cleanup_terminal: Option<ProcessCleanup>,
    increase_limit: Option<fn() -> std::io::Result<()>>,
    setup_logging: impl FnOnce(),
    mut log_event: impl FnMut(&str, &str, Value),
) -> ProcessSession {
    ignore_proxy_environment();
    setup_logging();
    log_event("info", "application_start", json!({}));
    if let Some(Err(error)) = increase_limit.map(|increase| increase()) {
        log_event(
            "warning",
            "open_file_limit_increase_failed",
            json!({"error":error.to_string()}),
        );
    }
    ProcessSession(cleanup_terminal)
}

pub fn initialize_process(cleanup_terminal: bool) -> ProcessSession {
    use crate::infrastructure::configuration::logger;
    initialize_process_with(
        cleanup_terminal.then(|| {
            Box::new(|sink: &NullDiagnosticSink| reset_terminal_title(sink)) as ProcessCleanup
        }),
        cfg!(unix).then_some(increase_file_limit),
        logger::setup_logging,
        |level, name, values| {
            if let Some(fields) = values.as_object() {
                logger::_emit_event(&level.to_ascii_uppercase(), name, fields);
            }
        },
    )
}
