from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys


def shell_utf8_env(*, env: dict[str, str]) -> dict[str, str]:
    """Configure Python subprocesses for UTF-8 on Windows"""
    result = dict(env)

    if sys.platform == "win32":
        result["PYTHONUTF8"] = "1"
        result["PYTHONIOENCODING"] = "utf-8"

    return result


def shell_process_args(*, command: str) -> tuple[str | list[str], bool]:
    """Select a UTF-8 PowerShell command on Windows and preserve POSIX shell use"""
    if sys.platform != "win32":
        return command, True

    encoding_setup = (
        "$null = & chcp.com 65001; "
        "$utf8 = [System.Text.UTF8Encoding]::new(); "
        "[Console]::InputEncoding = $utf8; "
        "[Console]::OutputEncoding = $utf8; "
        "$OutputEncoding = $utf8; "
    )
    script = encoding_setup + command + "\nif (-not $?) { exit 1 }"
    return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script], False


def attach_windows_job(*, process: subprocess.Popen) -> None:
    """Assign a spawned Windows process to a kill-on-close Job Object.

    The handle stays on the Popen instance so descendants remain owned even
    after the shell process exits. Assignment failures are surfaced: silently
    falling back would make tree cleanup an unsafe promise.
    """
    if sys.platform != "win32":
        return

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.TerminateProcess.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    limits = _ExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        if not kernel32.SetInformationJobObject(
            ctypes.c_void_p(handle), 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel32.AssignProcessToJobObject(ctypes.c_void_p(handle), ctypes.c_void_p(int(process._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception:
        kernel32.TerminateProcess(ctypes.c_void_p(int(process._handle)), 1)
        process.wait(timeout=5)
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        raise

    process._necli_job_handle = handle


def resume_windows_process(*, process: subprocess.Popen) -> None:
    """Resume a suspended process after Job assignment without a thread handle.

    CPython closes the primary-thread handle before returning from Popen on
    Windows. NtResumeProcess operates on Popen's process handle instead.
    """
    if sys.platform == "win32" and getattr(process, "_necli_suspended", False):
        ntdll = ctypes.WinDLL("ntdll")
        resume = ntdll.NtResumeProcess
        resume.argtypes = [ctypes.c_void_p]
        resume.restype = ctypes.c_long
        status = resume(ctypes.c_void_p(int(process._handle)))
        if status != 0:
            raise OSError(f"NtResumeProcess failed with NTSTATUS 0x{status & 0xffffffff:08x}")
        process._necli_suspended = False


def windows_suspended_creation_flags() -> int:
    """Return the Windows creation flag needed for race-free Job assignment."""
    return 0x00000004 if sys.platform == "win32" else 0


def close_windows_job(*, process: subprocess.Popen) -> None:
    """Close the process-tree ownership handle after all output is drained."""
    handle = getattr(process, "_necli_job_handle", None)
    if handle is not None:
        close_handle = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int
        close_handle(ctypes.c_void_p(handle))
        process._necli_job_handle = None


def terminate_process_tree(*, process: subprocess.Popen, force: bool = False) -> None:
    """Terminate an owned process tree and report failures"""
    if sys.platform != "win32":
        try:
            signum = signal.SIGTERM

            if force:
                signum = signal.SIGKILL

            os.killpg(process.pid, signum)
        except ProcessLookupError:
            pass

        return

    handle = getattr(process, "_necli_job_handle", None)
    if handle is not None and not force:
        if process.poll() is None:
            process.terminate()
        return
    if handle is not None and force:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateJobObject.restype = ctypes.c_int
        if not kernel32.TerminateJobObject(ctypes.c_void_p(handle), 1):
            if process.poll() is not None:
                return
            raise ctypes.WinError(ctypes.get_last_error())
        return

    try:
        result = subprocess.run(
            args=["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is not None:
            return

        raise

    if result.returncode != 0 and process.poll() is None:
        raise subprocess.CalledProcessError(
            returncode=result.returncode, cmd=result.args, output=result.stdout, stderr=result.stderr
        )
