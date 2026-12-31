//! Shell selection, UTF-8 environment and OS-specific process ownership.
use std::{
    collections::HashMap,
    io::{self, Read, Write},
    process::{Child, Command, Output, Stdio},
    sync::mpsc,
    time::{Duration, Instant},
};
use wait_timeout::ChildExt;

pub type Environment = HashMap<String, String>;
pub fn shell_utf8_env_for(mut env: Environment, windows: bool) -> Environment {
    if windows {
        env.insert("PYTHONUTF8".into(), "1".into());
        env.insert("PYTHONIOENCODING".into(), "utf-8".into());
    }
    env
}
pub fn shell_utf8_env(env: Environment) -> Environment {
    shell_utf8_env_for(env, cfg!(windows))
}
pub fn shell_process_args_for(command: &str, windows: bool) -> (Vec<String>, bool) {
    if !windows {
        return (vec![command.to_owned()], true);
    }
    let setup = concat!(
        "$null = & chcp.com 65001; ",
        "$utf8 = [System.Text.UTF8Encoding]::new(); ",
        "[Console]::InputEncoding = $utf8; ",
        "[Console]::OutputEncoding = $utf8; ",
        "$OutputEncoding = $utf8; "
    );
    let script = format!("{setup}{command}\nif (-not $?) {{ exit 1 }}");
    (
        vec![
            "powershell.exe".into(),
            "-NoLogo".into(),
            "-NoProfile".into(),
            "-NonInteractive".into(),
            "-Command".into(),
            script,
        ],
        false,
    )
}
pub fn shell_process_args(command: &str) -> (Vec<String>, bool) {
    shell_process_args_for(command, cfg!(windows))
}
pub fn shell_command(command: &str) -> Command {
    let (args, use_shell) = shell_process_args(command);
    if use_shell {
        let mut cmd = Command::new("/bin/sh");
        cmd.arg("-c").arg(&args[0]);
        cmd
    } else {
        let mut cmd = Command::new(&args[0]);
        cmd.args(&args[1..]);
        cmd
    }
}
pub fn windows_suspended_creation_flags() -> u32 {
    if cfg!(windows) {
        4
    } else {
        0
    }
}
#[derive(Debug, Default)]
pub struct Job {
    #[cfg(windows)]
    handle: Option<std::os::windows::io::OwnedHandle>,
}
#[cfg(not(windows))]
pub fn attach_windows_job(_process: &mut Child) -> io::Result<Job> {
    Ok(Job::default())
}
#[cfg(windows)]
#[allow(unsafe_code)]
pub fn attach_windows_job(process: &mut Child) -> io::Result<Job> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::System::JobObjects::*;
    // SAFETY: null attributes/name request an unnamed private job with default
    // security. The non-null result immediately transfers into OwnedHandle.
    let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    let handle = unsafe { OwnedHandle::from_raw_handle(raw) };
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    // SAFETY: limits is a valid initialized structure and both handles are
    // owned for the duration of these calls.
    let assigned = unsafe {
        SetInformationJobObject(
            raw,
            JobObjectExtendedLimitInformation,
            (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
            std::mem::size_of_val(&limits) as u32,
        ) != 0
            && AssignProcessToJobObject(raw, process.as_raw_handle()) != 0
    };
    if !assigned {
        let error = io::Error::last_os_error();
        let _ = process.kill();
        let _ = process.wait_timeout(Duration::from_secs(5));
        return Err(error);
    }
    Ok(Job {
        handle: Some(handle),
    })
}
pub fn resume_with(
    handle: usize,
    suspended: &mut bool,
    resume: impl FnOnce(usize) -> i32,
) -> io::Result<()> {
    if *suspended {
        let status = resume(handle);
        if status != 0 {
            return Err(io::Error::other(format!(
                "NtResumeProcess failed with NTSTATUS 0x{:08x}",
                status as u32
            )));
        }
        *suspended = false;
    }
    Ok(())
}
#[cfg(windows)]
#[allow(unsafe_code)]
pub fn resume_windows_process(process: &Child, suspended: &mut bool) -> io::Result<()> {
    use std::os::windows::io::AsRawHandle;
    #[link(name = "ntdll")]
    unsafe extern "system" {
        fn NtResumeProcess(handle: *mut std::ffi::c_void) -> i32;
    }
    // SAFETY: the borrowed child owns its process handle until this returns.
    resume_with(
        process.as_raw_handle() as usize,
        suspended,
        |handle| unsafe { NtResumeProcess(handle as *mut _) },
    )
}
#[cfg(not(windows))]
pub fn resume_windows_process(_process: &Child, _suspended: &mut bool) -> io::Result<()> {
    Ok(())
}
pub fn close_windows_job(job: &mut Job) {
    #[cfg(windows)]
    {
        job.handle.take();
    }
    #[cfg(not(windows))]
    let _ = job;
}
#[cfg(unix)]
#[allow(unsafe_code)]
pub fn terminate_process_tree(process: &mut Child, _job: &Job, force: bool) -> io::Result<()> {
    let pid = process.id();
    let signal = if force { libc::SIGKILL } else { libc::SIGTERM };
    // SAFETY: only the process group whose id equals the owned child's PID
    // is targeted. The child's group is created by setsid before exec.
    if unsafe { libc::killpg(pid as libc::pid_t, signal) } == 0 {
        return Ok(());
    }
    let e = io::Error::last_os_error();
    if e.raw_os_error() != Some(libc::ESRCH) {
        return Err(e);
    }
    Ok(())
}
pub fn check_taskkill(
    result: io::Result<Output>,
    exited: impl FnOnce() -> io::Result<bool>,
) -> io::Result<()> {
    match result {
        Ok(output) if output.status.success() => Ok(()),
        _ if exited()? => Ok(()),
        Err(e) => Err(e),
        Ok(output) => Err(io::Error::other(format!(
            "taskkill failed with {}: {}",
            output.status,
            String::from_utf8_lossy(&output.stderr)
        ))),
    }
}
#[cfg(windows)]
#[allow(unsafe_code)]
pub fn terminate_process_tree(process: &mut Child, job: &Job, force: bool) -> io::Result<()> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::System::JobObjects::TerminateJobObject;
    if let Some(handle) = &job.handle {
        if !force {
            if process.try_wait()?.is_none() {
                process.kill()?
            }
            return Ok(());
        }
        // SAFETY: the job is owned, still open and borrowed for this call.
        if unsafe { TerminateJobObject(handle.as_raw_handle(), 1) } == 0 {
            let error = io::Error::last_os_error();
            if process.try_wait()?.is_none() {
                return Err(error);
            }
        }
        return Ok(());
    }
    let mut cmd = Command::new("taskkill.exe");
    cmd.args(["/PID", &process.id().to_string(), "/T", "/F"]);
    let result = capture(&mut cmd, None, Duration::from_secs(10));
    check_taskkill(result, || Ok(process.try_wait()?.is_some()))
}
/// Prepare a new process group on POSIX and a suspended child on Windows.
#[allow(unsafe_code)]
pub fn configure_owned(cmd: &mut Command) {
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        // SAFETY: this pre-exec hook calls only async-signal-safe setsid(2).
        // A new session matches Popen(start_new_session=True).
        unsafe {
            cmd.pre_exec(|| {
                if libc::setsid() < 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_suspended_creation_flags());
    }
}
pub fn spawn_owned(cmd: &mut Command) -> io::Result<(Child, Job)> {
    configure_owned(cmd);
    let mut child = cmd.spawn()?;
    let result = (|| {
        let job = attach_windows_job(&mut child)?;
        let mut suspended = cfg!(windows);
        resume_windows_process(&child, &mut suspended)?;
        Ok(job)
    })();
    match result {
        Ok(job) => Ok((child, job)),
        Err(e) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(e)
        }
    }
}
/// Drain both pipes concurrently. The deadline covers stdin, stdout, stderr
/// and process exit, including inherited pipe handles in grandchildren.
pub fn capture(
    command: &mut Command,
    input: Option<Vec<u8>>,
    timeout: Duration,
) -> io::Result<Output> {
    capture_until(command, input, timeout, None)
}

pub(crate) fn capture_until(
    command: &mut Command,
    input: Option<Vec<u8>>,
    timeout: Duration,
    cancelled: Option<&(dyn Fn() -> bool + Send + Sync)>,
) -> io::Result<Output> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    if input.is_some() {
        command.stdin(Stdio::piped());
    }
    let (mut child, job) = if cancelled.is_some() {
        let (child, job) = spawn_owned(command)?;
        (child, Some(job))
    } else {
        (command.spawn()?, None)
    };
    let start = Instant::now();
    if let Some(data) = input {
        let mut stdin = child.stdin.take().unwrap();
        std::thread::spawn(move || {
            let _ = stdin.write_all(&data);
        });
    }
    fn drain(mut stream: impl Read + Send + 'static) -> mpsc::Receiver<io::Result<Vec<u8>>> {
        let (sender, receiver) = mpsc::channel();
        std::thread::spawn(move || {
            let mut out = Vec::new();
            let result = stream.read_to_end(&mut out).map(|_| out);
            let _ = sender.send(result);
        });
        receiver
    }
    let stdout = drain(child.stdout.take().unwrap());
    let stderr = drain(child.stderr.take().unwrap());
    let expired = || {
        io::Error::new(
            io::ErrorKind::TimedOut,
            format!("Command timed out after {} seconds", timeout.as_secs_f64()),
        )
    };
    let remaining = || {
        let left = timeout.saturating_sub(start.elapsed());
        if left.is_zero() || cancelled.is_some_and(|check| check()) {
            return Err(expired());
        }
        Ok(if cancelled.is_some() {
            left.min(Duration::from_millis(20))
        } else {
            left
        })
    };
    let read = |r: mpsc::Receiver<io::Result<Vec<u8>>>| loop {
        match r.recv_timeout(remaining()?) {
            Ok(data) => return data,
            Err(mpsc::RecvTimeoutError::Disconnected) => return Err(expired()),
            Err(mpsc::RecvTimeoutError::Timeout) => continue,
        }
    };
    let result = (|| {
        let status = loop {
            if let Some(status) = child.wait_timeout(remaining()?)? {
                break status;
            }
        };
        Ok(Output {
            status,
            stdout: read(stdout)?,
            stderr: read(stderr)?,
        })
    })();
    if result.is_err() {
        if let Some(job) = job {
            let _ = terminate_process_tree(&mut child, &job, true);
        }
        let _ = child.kill();
        let _ = child.wait();
    }
    result
}
pub fn decode_text(data: &[u8]) -> String {
    String::from_utf8_lossy(data)
        .replace("\r\n", "\n")
        .replace('\r', "\n")
}
pub fn exit_code(status: std::process::ExitStatus) -> i32 {
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        status
            .code()
            .unwrap_or_else(|| -status.signal().unwrap_or(1))
    }
    #[cfg(not(unix))]
    {
        status.code().unwrap_or(1)
    }
}

/// A process controller holds the job independently of the reaper.  The
/// shell can exit while its descendants still own our stdout/stderr pipes.
pub struct ProcessSignal {
    #[cfg(unix)]
    pid: u32,
    #[cfg(windows)]
    process: std::os::windows::io::OwnedHandle,
    #[cfg(windows)]
    job: Job,
}
impl ProcessSignal {
    pub fn new(child: &Child, _job: Job) -> io::Result<Self> {
        #[cfg(windows)]
        use std::os::windows::io::AsHandle;
        Ok(Self {
            #[cfg(unix)]
            pid: child.id(),
            #[cfg(windows)]
            process: child.as_handle().try_clone_to_owned()?,
            #[cfg(windows)]
            job: _job,
        })
    }

    #[cfg(unix)]
    #[allow(unsafe_code)]
    pub fn stop(&self, force: bool) -> io::Result<()> {
        // SAFETY: the PID is the process group of this supervisor's child.
        let signal = if force { libc::SIGKILL } else { libc::SIGTERM };
        if unsafe { libc::killpg(self.pid as libc::pid_t, signal) } == 0 {
            return Ok(());
        }
        let err = io::Error::last_os_error();
        if err.raw_os_error() == Some(libc::ESRCH) {
            Ok(())
        } else {
            Err(err)
        }
    }
    #[cfg(windows)]
    #[allow(unsafe_code)]
    pub fn stop(&self, force: bool) -> io::Result<()> {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::System::{
            JobObjects::TerminateJobObject,
            Threading::{TerminateProcess, WaitForSingleObject},
        };
        let job = self
            .job
            .handle
            .as_ref()
            .ok_or_else(|| io::Error::other("Missing process job"))?;
        let process = self.process.as_raw_handle();
        // SAFETY: both borrowed handles are owned by this controller.
        unsafe {
            if force {
                if TerminateJobObject(job.as_raw_handle(), 1) == 0
                    && WaitForSingleObject(process, 0) != 0
                {
                    return Err(io::Error::last_os_error());
                }
            } else if WaitForSingleObject(process, 0) != 0
                && TerminateProcess(process, 1) == 0
                && WaitForSingleObject(process, 0) != 0
            {
                return Err(io::Error::last_os_error());
            }
        }
        Ok(())
    }
}

pub fn shell_cli_command(command: &str, argv: Option<&[String]>) -> io::Result<Command> {
    if let Some(argv) = argv {
        let (program, arguments) = argv
            .split_first()
            .ok_or_else(|| io::Error::other("Missing shell command"))?;
        let mut cmd = Command::new(program);
        cmd.args(arguments);
        return Ok(cmd);
    }
    if cfg!(windows) {
        return Ok(shell_command(command));
    }
    let mut cmd = Command::new("/bin/bash");
    cmd.arg("-c").arg(command);
    Ok(cmd)
}
