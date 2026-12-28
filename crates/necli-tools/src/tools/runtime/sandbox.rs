use crate::application::workspace_context::{resolve_non_strict, SandboxDenied};
use indexmap::IndexMap;
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
};

pub(crate) fn launcher() -> Option<&'static str> {
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::fs::PermissionsExt;
        for path in ["/usr/bin/bwrap", "/bin/bwrap"] {
            if std::fs::metadata(path)
                .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
            {
                return Some(path);
            }
        }
    }
    None
}
pub fn sandbox_shell_args(
    command: &str,
    working_directory: &Path,
    roots: &[PathBuf],
    env: &IndexMap<String, String>,
) -> Result<Vec<String>, SandboxDenied> {
    sandbox_shell_args_with(launcher(), command, working_directory, roots, env, None)
}
pub fn sandbox_shell_args_with(
    launcher: Option<&str>,
    command: &str,
    working_directory: &Path,
    roots: &[PathBuf],
    env: &IndexMap<String, String>,
    attachments: Option<&Path>,
) -> Result<Vec<String>, SandboxDenied> {
    let launcher = launcher.ok_or_else(|| {
        SandboxDenied("[sandbox] Restricted shell requires Linux with Bubblewrap (bwrap)".into())
    })?;
    if roots.is_empty() {
        return Err(SandboxDenied(
            "[sandbox] No configured folders are available".into(),
        ));
    }
    for root in roots.iter().map(PathBuf::as_path).chain(attachments) {
        if root.parent().is_none()
            || matches!(
                root.components()
                    .nth(1)
                    .and_then(|c| c.as_os_str().to_str()),
                Some("dev" | "proc" | "sys")
            )
            || !root.is_absolute()
        {
            return Err(SandboxDenied(format!(
                "[sandbox] Cannot mount special filesystem root: {}",
                root.display()
            )));
        }
    }
    let mut args = vec![
        launcher,
        "--unshare-user",
        "--unshare-all",
        "--die-with-parent",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
    ];
    for path in [
        "/usr/bin",
        "/usr/sbin",
        "/usr/lib",
        "/usr/lib32",
        "/usr/lib64",
        "/usr/libx32",
        "/usr/share",
        "/bin",
        "/sbin",
        "/lib",
        "/lib32",
        "/lib64",
        "/libx32",
    ] {
        args.extend(["--ro-bind-try", path, path])
    }
    let mut seen = HashSet::new();
    let mut sorted = roots.iter().filter(|p| seen.insert(*p)).collect::<Vec<_>>();
    sorted.sort_by_key(|p| p.components().count());
    for root in sorted {
        if root
            .ancestors()
            .skip(1)
            .any(|p| roots.iter().any(|other| p == other))
        {
            continue;
        }
        let path = root
            .to_str()
            .ok_or_else(|| SandboxDenied("[sandbox] Folder name is not valid UTF-8".into()))?;
        args.extend(["--bind", path, path]);
    }
    if let Some(input) = attachments.filter(|dir| !roots.iter().any(|r| dir.starts_with(r))) {
        let path = input
            .to_str()
            .ok_or_else(|| SandboxDenied("[sandbox] Folder name is not valid UTF-8".into()))?;
        args.extend(["--ro-bind", path, path]);
    }
    let mut dir = resolve_non_strict(working_directory)
        .map_err(|e| SandboxDenied(format!("[sandbox] {e}")))?;
    if !roots.iter().any(|root| dir.starts_with(root)) {
        dir = "/".into();
    }
    let path = env
        .get("PATH")
        .ok_or_else(|| SandboxDenied("[sandbox] Missing PATH".into()))?;
    args.extend([
        "--remount-ro",
        "/",
        "--chdir",
        dir.to_str().unwrap_or("/"),
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "PATH",
        path,
        "--setenv",
        "LC_ALL",
        "C.UTF-8",
    ]);
    if let Some(venv) = env.get("VIRTUAL_ENV") {
        args.extend(["--setenv", "VIRTUAL_ENV", venv]);
    }
    args.extend(["--", "/bin/bash", "-c", command]);
    Ok(args.into_iter().map(str::to_string).collect())
}
#[cfg(all(test, unix))]
mod tests {
    use super::*;
    #[test]
    fn cannot_mount_special_folders() {
        let env = IndexMap::from([("PATH".into(), "/bin".into())]);
        for path in ["/", "/dev", "/proc/42", "/sys/kernel"] {
            assert!(sandbox_shell_args_with(
                Some("/usr/bin/bwrap"),
                "x",
                Path::new("/"),
                &[path.into()],
                &env,
                None
            )
            .is_err());
        }
        let args = sandbox_shell_args_with(
            Some("/usr/bin/bwrap"),
            "x",
            Path::new("/tmp"),
            &["/work".into(), "/work/sub".into()],
            &env,
            None,
        )
        .unwrap();
        assert_eq!(args.iter().filter(|s| *s == "--bind").count(), 1);
        assert!(args.windows(2).any(|a| a == ["--chdir", "/"]));
    }
}
