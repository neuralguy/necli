use crate::{
    application::diagnostics::NullDiagnosticSink,
    interfaces::cli::ui::terminal_title::reset_terminal_title,
};
pub use necli_runtime::process::{initialize_process_with, ProcessCleanup, ProcessSession};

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

pub fn initialize_process(cleanup_terminal: bool) -> ProcessSession {
    necli_runtime::process::initialize_process(cleanup_terminal.then(|| {
        Box::new(|sink: &NullDiagnosticSink| reset_terminal_title(sink)) as ProcessCleanup
    }))
}
