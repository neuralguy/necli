use std::{
    ffi::OsStr,
    fs,
    io::{Read, Write},
    path::PathBuf,
    process::{Command, Stdio},
    time::Duration,
};
use wait_timeout::ChildExt;

fn executable(path: &PathBuf) -> bool {
    let Ok(meta) = fs::metadata(path) else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        meta.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn which(name: &str, path: Option<&OsStr>) -> Option<PathBuf> {
    std::env::split_paths(path?)
        .map(|root| root.join(name))
        .find(executable)
}

#[cfg(unix)]
#[allow(unsafe_code)]
fn detach(command: &mut Command) {
    use std::os::unix::process::CommandExt;
    // SAFETY: the post-fork callback calls the async-signal-safe setsid syscall
    // and does not touch shared process state.
    unsafe {
        command.pre_exec(|| {
            if libc::setsid() == -1 {
                Err(std::io::Error::last_os_error())
            } else {
                Ok(())
            }
        });
    }
}

#[cfg(not(unix))]
fn detach(_: &mut Command) {}

/// Exact byte representation expected by each OS clipboard helper.
#[doc(hidden)]
pub fn clipboard_input(program: &str, text: &str) -> Vec<u8> {
    if program == "clip.exe" {
        [0xffu8, 0xfe]
            .into_iter()
            .chain(text.encode_utf16().flat_map(u16::to_le_bytes))
            .collect()
    } else {
        text.as_bytes().to_vec()
    }
}

/// Copy text with the first available platform clipboard tool.
pub fn copy_to_clipboard(text: &str) -> Option<String> {
    if text.is_empty() {
        return Some("empty text".into());
    }
    let env = std::env::vars_os().collect::<Vec<_>>();
    let path = env
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case("PATH"))
        .map(|(_, v)| v.as_os_str());
    const PS:&str="[Console]::InputEncoding = [Text.UTF8Encoding]::new($false); [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); Set-Clipboard -Value ([Console]::In.ReadToEnd())";
    let items: [(&str, &[&str], bool); 4] = [
        ("wl-copy", &[], false),
        ("xclip", &["-selection", "clipboard"], true),
        ("xsel", &["--clipboard", "--input"], true),
        ("pbcopy", &[], false),
    ];
    let mut candidates = items.to_vec();
    if cfg!(windows) && which("powershell.exe", path).is_some() {
        candidates.push((
            "powershell.exe",
            &["-NoProfile", "-NonInteractive", "-Command", PS],
            false,
        ));
    } else {
        candidates.push(("clip.exe", &[], false));
    }
    let mut last_err = "no clipboard tool found (wl-copy/xclip/xsel/pbcopy/clip.exe)".to_owned();
    for (name, args, detached) in candidates {
        let Some(program) = which(name, path) else {
            continue;
        };
        let mut c = Command::new(program);
        c.args(args)
            .env_clear()
            .envs(env.iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::piped())
            .stdout(Stdio::null());
        if detached {
            c.stderr(Stdio::null());
            detach(&mut c);
        } else {
            c.stderr(Stdio::piped());
        }
        let mut child = match c.spawn() {
            Ok(child) => child,
            Err(e) => {
                last_err = format!("{name}: {e}");
                continue;
            }
        };
        let Some(mut stdin) = child.stdin.take() else {
            last_err = format!("{name}: write failed: clipboard process stdin is unavailable");
            let _ = child.kill();
            let _ = child.wait();
            continue;
        };
        let data = clipboard_input(name, text);
        if detached {
            let result = stdin.write_all(&data);
            drop(stdin);
            if let Err(e) = result {
                last_err = format!("{name}: write failed: {e}");
                let _ = child.kill();
                let _ = child.wait_timeout(Duration::from_secs(1));
                continue;
            }
            // Reap the detached helper after it exits, without delaying the caller.
            std::thread::spawn(move || {
                let _ = child.wait();
            });
            return None;
        }
        let write = std::thread::spawn(move || stdin.write_all(&data));
        let mut stderr = child.stderr.take().expect("stderr was piped");
        let read = std::thread::spawn(move || {
            let mut b = Vec::new();
            let _ = stderr.read_to_end(&mut b);
            b
        });
        match child.wait_timeout(Duration::from_secs(5)) {
            Ok(Some(status)) => {
                let _ = write.join();
                let buf = read.join().unwrap_or_default();
                if status.success() {
                    return None;
                }
                let short: String = String::from_utf8_lossy(&buf)
                    .trim()
                    .chars()
                    .take(200)
                    .collect();
                last_err = format!("{name} exit {}: {short}", status.code().unwrap_or(-1));
            }
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                last_err = format!("{name}: command timed out after 5 seconds");
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                last_err = format!("{name}: {e}");
            }
        }
    }
    Some(last_err)
}
