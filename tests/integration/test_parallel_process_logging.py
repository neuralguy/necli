import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime

import pytest


def test_silent_process_does_not_create_log_directory(tmp_path):
    """Leave no log tree when all records are filtered out"""
    log_root = tmp_path / "logs"
    result = subprocess.run(
        args=[sys.executable, "-c", """
from pathlib import Path
import os
from necli.infrastructure.configuration.logger import logger, setup_logging

setup_logging()
logger.debug("filtered out")
assert not Path(os.environ["NECLI_LOG_DIR"]).exists()
logger.remove()
"""],
        env={**os.environ, "NECLI_LOG_DIR": str(log_root), "NECLI_DEBUG": "0", "NECLI_LOG_CONSOLE": "0"},
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    assert not log_root.exists()


def test_oversized_first_record_does_not_archive_empty_log(tmp_path):
    """Write a large first record intact and archive it only on the next write"""
    result = subprocess.run(
        args=[sys.executable, "-c", """
import os
from pathlib import Path
from necli.infrastructure.configuration.logger import log_api_raw, setup_logging

setup_logging()
log_api_raw(response={"payload": "x" * 1_100_000}, request_id=1)
root = Path(os.environ["NECLI_LOG_DIR"])
assert list(root.rglob("*.zip")) == []
log_api_raw(response={"payload": "next"}, request_id=2)
"""],
        env={**os.environ, "NECLI_LOG_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    (archive_path,) = tmp_path.rglob(pattern="api_raw.log.zip")

    with zipfile.ZipFile(file=archive_path) as archive:
        (entry,) = archive.namelist()
        record = json.loads(s=archive.read(name=entry).split(b"|", 3)[3])

    assert record == {"payload": "x" * 1_100_000}


@pytest.mark.parametrize(argnames="process_count", argvalues=[1, 17])
def test_process_logs_isolate_startup_and_archive_rotation(tmp_path, process_count):
    """Keep concurrent startup and rotated API records isolated from existing logs"""
    log_root = tmp_path / "logs"
    log_root.mkdir()
    existing_archive = log_root / "api_raw.log.zip"

    with zipfile.ZipFile(file=existing_archive, mode="w") as archive:
        archive.writestr(zinfo_or_arcname="previous.log", data="previous run")

    existing_bytes = existing_archive.read_bytes()
    environment = {
        **os.environ,
        "NECLI_LOG_DIR": str(log_root),
        "NECLI_LOG_CONSOLE": "0",
    }
    program = """
import os
from necli.infrastructure.configuration.logger import (
    log_api_raw, log_api_user, log_tool_call, logger, setup_logging,
)

setup_logging()
setup_logging()
pid = os.getpid()
log_api_user(full_text=f"request-{pid}", request_id=1)
log_tool_call(tool_name="read", args={"path": "input.txt"}, output=f"result-{pid}", request_id=1)
logger.warning(f"warning-{pid}")

for sequence in range(6):
    log_api_raw(response={"pid": pid, "sequence": sequence, "payload": "x" * 600_000}, request_id=1)

logger.remove()
print(pid)
"""
    started_at = datetime.now().astimezone().replace(microsecond=0)
    processes = [
        subprocess.Popen(
            args=[sys.executable, "-c", program],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(process_count)
    ]
    results = []

    try:
        for process in processes:
            stdout, stderr = process.communicate(timeout=90)
            results.append((process.returncode, stdout, stderr))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

    for returncode, stdout, stderr in results:
        assert returncode == 0, (stdout, stderr)
        assert stderr == ""

    assert existing_archive.read_bytes() == existing_bytes
    directories = sorted(path for path in log_root.iterdir() if path.is_dir())
    finished_at = datetime.now().astimezone().replace(microsecond=0)
    assert len(directories) == process_count
    expected_pids = {int(stdout.strip()) for _, stdout, _ in results}
    observed_pids = set()

    for directory in directories:
        active_record = json.loads((directory / "api_raw.log").read_text().split("|", 3)[3])
        pid = active_record["pid"]
        observed_pids.add(pid)
        timestamp, process = directory.name.rsplit("_process-", 1)
        assert process.split("-", 1)[0] == str(pid)
        logged_at = datetime.strptime(timestamp, "%Y-%m-%d_%H-%M-%S").astimezone()
        assert started_at <= logged_at <= finished_at
        assert active_record == {"pid": pid, "sequence": 5, "payload": "x" * 600_000}
        assert (directory / "api.log").read_text().split("|", 4)[4] == f"request-{pid}\n"
        tool_record = json.loads((directory / "tools_raw.log").read_text().split("|", 3)[3])
        assert tool_record == {
            "tool": "read",
            "args": {"path": "input.txt"},
            "output": f"result-{pid}",
        }
        assert (directory / "tools.log").is_file()
        assert {path.relative_to(directory).as_posix() for path in directory.rglob(pattern="*")} == {
            "api.log", "api_raw.log", "api_raw.log.zip", "tools.log", "tools_raw.log", "root", "root/warnings.log",
        }
        warning = (directory / "root" / "warnings.log").read_text(encoding="utf-8")
        assert warning.split("|", 4)[4] == f"warning-{pid}\n"

        if os.name == "posix":
            assert directory.stat().st_mode & 0o077 == 0

        with zipfile.ZipFile(file=directory / "api_raw.log.zip", mode="r") as archive:
            assert archive.testzip() is None
            records = [
                json.loads(archive.read(name=name).decode().split("|", 3)[3])
                for name in archive.namelist()
            ]

        assert records == [
            {"pid": pid, "sequence": sequence, "payload": "x" * 600_000}
            for sequence in range(2, 5)
        ]

    assert observed_pids == expected_pids
