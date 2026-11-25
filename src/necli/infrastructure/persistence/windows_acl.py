from __future__ import annotations

import csv
import ctypes
import os
import subprocess
from ctypes import wintypes
from pathlib import Path


def _set_private_dacl(*, path: Path, sid: str, directory: bool) -> None:
    """Install a protected DACL in one security descriptor update"""
    advapi = ctypes.WinDLL(name="advapi32", use_last_error=True)
    kernel = ctypes.WinDLL(name="kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    get_dacl = advapi.GetSecurityDescriptorDacl
    get_dacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    get_dacl.restype = wintypes.BOOL
    set_security = advapi.SetNamedSecurityInfoW
    set_security.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    set_security.restype = wintypes.DWORD
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    inheritance = ""

    if directory:
        inheritance = "OICI"

    if not convert(f"D:P(A;{inheritance};FA;;;{sid})", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(code=ctypes.get_last_error())

    try:
        present = wintypes.BOOL()
        defaulted = wintypes.BOOL()
        dacl = ctypes.c_void_p()

        if not get_dacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(code=ctypes.get_last_error())

        if not present.value or not dacl.value:
            raise OSError("Private Windows ACL has no DACL")

        error = set_security(str(path), 1, 0x80000004, None, None, dacl, None)

        if error:
            raise ctypes.WinError(code=error)

    finally:
        kernel.LocalFree(descriptor)


def secure_private_path(*, path: Path, directory: bool = False) -> None:
    """Replace the Windows DACL atomically with access for the current user"""
    if os.name != "nt":
        return

    result = subprocess.run(
        args=["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        check=True,
    )
    rows = list(csv.reader(result.stdout.decode(encoding="utf-8", errors="replace").splitlines()))

    if len(rows) != 1 or len(rows[0]) != 2 or not rows[0][1].startswith("S-1-"):
        raise OSError("Cannot determine current Windows user SID for private ACL")

    _set_private_dacl(path=path, sid=rows[0][1], directory=directory)
