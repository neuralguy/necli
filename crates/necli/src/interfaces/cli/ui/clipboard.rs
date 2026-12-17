use crate::core::ports::diagnostics::DiagnosticSink;
use std::{
    io,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use wait_timeout::ChildExt;

/// Best-effort expiration of the current profile's clipboard files. A missing
/// or inaccessible cache never prevents shell startup.
pub fn cleanup_old_images(directory: &Path, max_age_hours: u64) {
    let Some(cutoff) =
        SystemTime::now().checked_sub(Duration::from_secs(max_age_hours.saturating_mul(3600)))
    else {
        return;
    };
    let Ok(files) = std::fs::read_dir(directory) else {
        return;
    };
    for entry in files {
        let Ok(file) = entry else { return };
        let path = file.path();
        if !path.is_file() {
            continue;
        }
        let Ok(modified) = path.metadata().and_then(|m| m.modified()) else {
            return;
        };
        if modified < cutoff {
            if let Err(error) = std::fs::remove_file(path) {
                if error.kind() != io::ErrorKind::NotFound {
                    return;
                }
            }
        }
    }
}

type ImageCapture = dyn Fn(&Path) -> Option<PathBuf> + Send + Sync;
type TextCopy = dyn Fn(&str) -> Option<String> + Send + Sync;
type ImageReader<'a> = dyn Fn(&Path) -> Result<Option<PathBuf>, String> + 'a;

/// A local shell can supply its own clipboard without global test hooks.
#[doc(hidden)]
pub struct ClipboardIo {
    pub capture_image: Option<Arc<ImageCapture>>,
    pub read_text: Arc<dyn Fn() -> String + Send + Sync>,
    pub copy_text: Arc<TextCopy>,
}

impl Default for ClipboardIo {
    fn default() -> Self {
        Self {
            capture_image: None,
            read_text: Arc::new(get_real_clipboard_text),
            copy_text: Arc::new(super::clipboard_copy::copy_to_clipboard),
        }
    }
}

impl ClipboardIo {
    pub fn with_diagnostics(diagnostics: Arc<dyn DiagnosticSink>) -> Self {
        Self {
            read_text: Arc::new(move || {
                get_clipboard_text_reported_with(
                    std::env::consts::OS,
                    crate::infrastructure::clipboard::read_windows_clipboard_text,
                    read_bytes_reported,
                    Some(diagnostics.as_ref()),
                )
            }),
            ..Self::default()
        }
    }
}

pub fn normalize_clipboard_text(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

pub fn get_real_clipboard_text() -> String {
    get_clipboard_text_with(
        std::env::consts::OS,
        crate::infrastructure::clipboard::read_windows_clipboard_text,
        read_bytes,
    )
}

#[doc(hidden)]
pub fn get_clipboard_text_with(
    platform: &str,
    read_windows: impl FnOnce() -> String,
    mut read_command: impl FnMut(&str, &[&str], u64) -> Option<Vec<u8>>,
) -> String {
    get_clipboard_text_reported_with(
        platform,
        read_windows,
        |program, args, timeout| Ok(read_command(program, args, timeout)),
        None,
    )
}

#[doc(hidden)]
pub fn get_clipboard_text_reported_with(
    platform: &str,
    read_windows: impl FnOnce() -> String,
    mut read_command: impl FnMut(&str, &[&str], u64) -> io::Result<Option<Vec<u8>>>,
    diagnostics: Option<&dyn DiagnosticSink>,
) -> String {
    if platform == "windows" {
        return read_windows();
    }
    let commands: &[(&str, &[&str])] = if platform == "macos" {
        &[("pbpaste", &[])]
    } else {
        &[
            ("xclip", &["-selection", "clipboard", "-o"]),
            ("xsel", &["--clipboard", "--output"]),
            ("wl-paste", &["--no-newline"]),
        ]
    };
    for &(program, arguments) in commands {
        match read_command(program, arguments, 2) {
            Ok(Some(bytes)) => return String::from_utf8_lossy(&bytes).into_owned(),
            Ok(None) => {}
            Err(error) if platform != "macos" && error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => {
                if let Some(sink) = diagnostics {
                    sink.record(
                        "debug",
                        "prompt.clipboard_read_failed",
                        "Terminal prompt operation failed",
                        serde_json::json!({"error":error.to_string(),"error_type":"OSError"})
                            .as_object()
                            .unwrap(),
                    );
                }
            }
        }
    }
    String::new()
}
fn read_bytes(name: &str, args: &[&str], timeout: u64) -> Option<Vec<u8>> {
    read_bytes_reported(name, args, timeout).ok().flatten()
}

fn read_bytes_reported(name: &str, args: &[&str], timeout: u64) -> io::Result<Option<Vec<u8>>> {
    let mut child = Command::new(name)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let Some(mut pipe) = child.stdout.take() else {
        let _ = child.kill();
        let _ = child.wait();
        return Err(io::Error::other("clipboard subprocess has no output pipe"));
    };
    let reader = std::thread::spawn(move || {
        use std::io::Read;
        let mut bytes = Vec::new();
        (&mut pipe).take(32 * 1024 * 1024).read_to_end(&mut bytes)?;
        io::Result::Ok(bytes)
    });
    match child.wait_timeout(Duration::from_secs(timeout)) {
        Ok(Some(status)) if status.success() => reader
            .join()
            .map_err(|_| io::Error::other("clipboard subprocess reader stopped"))?
            .map(Some),
        Ok(Some(_)) => Ok(None),
        result => {
            let _ = child.kill();
            let _ = child.wait();
            result.map(|_| None)
        }
    }
}

pub fn grab_image_from_clipboard(
    directory: &Path,
    native_reader: Option<&ImageReader<'_>>,
) -> Option<PathBuf> {
    grab_image_from_clipboard_with(directory, native_reader, read_bytes)
}

#[doc(hidden)]
pub fn grab_image_from_clipboard_with(
    directory: &Path,
    native_reader: Option<&ImageReader<'_>>,
    mut read_command: impl FnMut(&str, &[&str], u64) -> Option<Vec<u8>>,
) -> Option<PathBuf> {
    std::fs::create_dir_all(directory).ok()?;
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .ok()?
        .as_millis();
    let dest = directory.join(format!("clip_{now}.png"));
    if let Some(targets) = read_command(
        "xclip",
        &["-selection", "clipboard", "-t", "TARGETS", "-o"],
        3,
    ) {
        let types = String::from_utf8_lossy(&targets).to_ascii_lowercase();
        if let Some(mime) = ["image/png", "image/jpeg", "image/bmp"]
            .into_iter()
            .find(|mime| types.contains(mime))
        {
            if let Some(bytes) =
                read_command("xclip", &["-selection", "clipboard", "-t", mime, "-o"], 5)
                    .filter(|bytes| bytes.len() >= 100)
            {
                if std::fs::write(&dest, bytes).is_ok() {
                    return Some(dest);
                }
            }
        }
    }
    for (program, args) in [
        ("wl-paste", &["--type", "image/png"][..]),
        ("pngpaste", &["-"][..]),
    ] {
        if let Some(bytes) = read_command(program, args, 5).filter(|bytes| bytes.len() >= 100) {
            if std::fs::write(&dest, bytes).is_ok() {
                return Some(dest);
            }
        }
    }
    native_reader.and_then(|read| read(&dest).ok().flatten())
}

#[cfg(test)]
mod expiry_tests {
    #[test]
    fn purge_only_expired_clipboard_files() {
        use super::*;
        let cache = tempfile::tempdir().unwrap();
        let path = cache.path();
        let old = path.join("old.png");
        let new = path.join("new.png");
        let nested = path.join("nested");
        std::fs::create_dir(&nested).unwrap();
        std::fs::File::create(&old)
            .unwrap()
            .set_modified(UNIX_EPOCH)
            .unwrap();
        std::fs::File::create(&new).unwrap();
        cleanup_old_images(path, 24);
        assert!(!old.exists());
        assert!(new.is_file() && nested.is_dir());
        cleanup_old_images(&path.join("missing"), 24);
    }
}
