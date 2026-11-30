from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from urllib.request import Request, urlopen


class InstallError(RuntimeError):
    """Describe an installation error that can be shown without a traceback"""


def animate(line: str, done: Event) -> None:
    """Refresh the activity indicator until the current step ends"""
    while not done.is_set():
        for frame in "|/-\\":
            print(f"\r{line} {frame}", end="", flush=True)

            if done.wait(timeout=0.12):
                return


@contextmanager
def step(number: int, total: int, label: str) -> Iterator[None]:
    """Show overall progress and mark the outcome of one installation step"""
    pending = f"{'=' * (number - 1)}>{'-' * (total - number)}"
    complete = f"{'=' * number}{'-' * (total - number)}"
    line = f"[{number}/{total}] [{pending}] {label}"
    done = Event()
    worker = None

    if sys.stdout.isatty():
        width = shutil.get_terminal_size().columns
        worker = Thread(target=animate, kwargs={"line": line[: max(0, width - 3)], "done": done})
        worker.start()
    else:
        print(line, flush=True)

    success = False

    try:
        yield
        success = True
    finally:
        done.set()

        if worker is not None:
            worker.join()

        if success:
            result = "OK"
            bar = complete
        else:
            result = "FAILED"
            bar = pending

        if worker is not None:
            print("\r", end="")

        print(f"[{number}/{total}] [{bar}] {label} - {result}", flush=True)


def run(command: list[str | Path], *, cwd: Path, env: dict[str, str]) -> str:
    """Return captured stdout and expose subprocess output only on failure"""
    result = subprocess.run(
        args=command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if result.returncode:
        details = "\n".join(part.strip() for part in (result.stderr, result.stdout) if part.strip())
        message = f"{Path(command[0]).name} exited with code {result.returncode}"

        if details:
            message = f"{message}\n{details}"

        raise InstallError(message)

    return result.stdout.strip()


def ensure_uv(root: Path, env: dict[str, str], windows: bool) -> Path:
    """Reuse uv or run the official installer for the current platform"""
    if windows:
        executable = "uv.exe"
        script_name = "install.ps1"
    else:
        executable = "uv"
        script_name = "install.sh"

    destination = Path.home() / ".local" / "bin"
    uv = shutil.which(cmd=executable)

    if uv is not None:
        return Path(uv).absolute()

    if (destination / executable).is_file():
        return destination / executable

    install_env = env | {"UV_INSTALL_DIR": str(destination), "UV_NO_MODIFY_PATH": "1"}
    install_env.pop("UV_UNMANAGED_INSTALL", None)

    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / script_name

        request = Request(
            url=f"https://astral.sh/uv/{script_name}",
            headers={"User-Agent": "necli-installer"},
        )

        with urlopen(url=request, timeout=60) as response:
            with script.open(mode="wb") as output:
                shutil.copyfileobj(fsrc=response, fdst=output)

        if windows:
            powershell = shutil.which(cmd="powershell.exe") or shutil.which(cmd="pwsh.exe")

            if powershell is None:
                raise InstallError("PowerShell is required to install uv on Windows")

            command = [
                powershell,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                script,
            ]
        else:
            command = ["/bin/sh", script]

        run(command=command, cwd=root, env=install_env)

    if not (destination / executable).is_file():
        raise InstallError(f"The uv installer did not create {destination / executable}")

    return destination / executable


def publish_command(source: Path, directory: Path, env: dict[str, str], windows: bool) -> Path:
    """Publish the environment's console entry point in the user's executable directory"""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / source.name

    with tempfile.TemporaryDirectory(dir=directory) as staging:
        launcher = Path(staging) / source.name

        if windows:
            shutil.copyfile(src=source, dst=launcher)
        else:
            launcher.symlink_to(target=source)

        run(command=[launcher, "--help"], cwd=Path(staging), env=env)
        launcher.replace(target=target)

    return target


def install(root: Path, system: str) -> None:
    """Install from the checkout and report how to start the command"""
    total = 6
    windows = system == "Windows"
    name = "necli"

    print(f"\n  {name} installer\n", flush=True)

    with step(number=1, total=total, label=f"Check platform: {system} ({platform.machine()})"):
        if not windows and os.name != "posix":
            raise InstallError(f"Unsupported platform: {system}")

        if not all((root / name).is_file() for name in ("pyproject.toml", "uv.lock")):
            raise InstallError("Run this installer from a complete repository checkout")

    venv = root / ".venv"
    env = os.environ | {"UV_PROJECT_ENVIRONMENT": str(venv), "UV_NO_PROGRESS": "1"}

    with step(number=2, total=total, label="Find or install uv"):
        uv = ensure_uv(root=root, env=env, windows=windows)
        run(command=[uv, "--version"], cwd=root, env=env)

    with step(number=3, total=total, label="Prepare the .venv environment"):
        if not (venv / "pyvenv.cfg").is_file():
            run(command=[uv, "venv", venv], cwd=root, env=env)

    with step(number=4, total=total, label="Install locked dependencies with uv sync"):
        run(command=[uv, "sync", "--locked", "--inexact"], cwd=root, env=env)

    if windows:
        source = venv / "Scripts" / f"{name}.exe"
    else:
        source = venv / "bin" / name

    with step(number=5, total=total, label=f"Create and check the {name} command"):
        directory = Path(run(command=[uv, "tool", "dir", "--bin"], cwd=root, env=env)).resolve()
        launcher = publish_command(source=source, directory=directory, env=env, windows=windows)
        env["UV_TOOL_BIN_DIR"] = str(directory)

    path_changed = False
    path_error = None

    try:
        with step(number=6, total=total, label="Make the command available on PATH"):
            if not any(Path(entry).resolve() == directory for entry in os.get_exec_path(env=env)):
                run(command=[uv, "tool", "update-shell"], cwd=root, env=env)
                path_changed = True
    except InstallError as exc:
        path_error = exc

    print(f"\nInstalled command: {launcher}")

    if path_error is not None:
        print(f"Automatic PATH update failed: {path_error}", file=sys.stderr)
        print(f"Add {directory} to your user PATH or run the executable at the path above")
    elif path_changed:
        print("Open a new terminal to use the updated PATH")
    else:
        current = shutil.which(cmd=name)

        if current is not None and Path(current).resolve() != launcher.resolve():
            print(f"Another command is earlier on PATH: {current}")
            print(f"Move {directory} before it on PATH or use the executable at the path above")

    print(f"\n  {name} cli              Start an interactive session")
    print(f'  {name} run "Your task"  Run a task without the interactive UI')
    print(f"  {name} serve            Start the HTTP server")
    print(f"  {name} --help           Show all commands")


def main() -> int:
    """Run the installer and translate expected failures to a process exit code"""
    try:
        install(root=Path(__file__).resolve().parent, system=platform.system())
    except (InstallError, OSError) as exc:
        print(f"\nInstallation failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInstallation cancelled", file=sys.stderr)
        return 130

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
