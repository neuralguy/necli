import sys
from pathlib import Path
from shutil import which

from necli.application.workspace_context import SandboxDenied


def sandbox_shell_args(*, command: str, working_directory: Path, roots: tuple[Path, ...], env: dict[str, str]) -> tuple[str, ...]:
    """Build a Linux shell launch in a private mount, network, and process namespace"""
    launcher = None

    if sys.platform == "linux":
        launcher = which(cmd="bwrap", path="/usr/bin:/bin")

    if launcher is None:
        raise SandboxDenied("[sandbox] Restricted shell requires Linux with Bubblewrap (bwrap)")

    if not roots:
        raise SandboxDenied("[sandbox] No configured folders are available")

    for root in roots:
        if root == Path(root.anchor) or root.parts[1] in {"dev", "proc", "sys"}:
            raise SandboxDenied(f"[sandbox] Cannot mount special filesystem root: {root}")

    args = [launcher, "--unshare-user", "--unshare-all", "--die-with-parent", "--cap-drop", "ALL", "--clearenv",
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]

    for system in ("/usr/bin", "/usr/sbin", "/usr/lib", "/usr/lib32", "/usr/lib64", "/usr/libx32", "/usr/share",
                   "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32"):
        args.extend(("--ro-bind-try", system, system))

    for root in sorted(set(roots), key=lambda path: len(path.parts)):
        if any(parent in roots for parent in root.parents):
            continue

        args.extend(("--bind", str(root), str(root)))

    directory = working_directory.resolve()

    if not any(directory.is_relative_to(root) for root in roots):
        directory = Path("/")

    args.extend(("--remount-ro", "/", "--chdir", str(directory), "--setenv", "HOME", "/tmp", "--setenv", "TMPDIR", "/tmp",
                 "--setenv", "PATH", env["PATH"], "--setenv", "LC_ALL", "C.UTF-8"))

    if "VIRTUAL_ENV" in env:
        args.extend(("--setenv", "VIRTUAL_ENV", env["VIRTUAL_ENV"]))

    args.extend(("--", "/bin/bash", "-c", command))
    return tuple(args)
