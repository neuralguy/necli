import json
import os
import subprocess
import sys
import zipfile

import pytest


@pytest.mark.parametrize("process_count", [1, 17])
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

for sequence in range(6):
    log_api_raw(response={"pid": pid, "sequence": sequence, "payload": "x" * 600_000}, request_id=1)

logger.remove()
print(pid)
"""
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
    directories = sorted(log_root.glob("process-*"))
    assert len(directories) == process_count
    expected_pids = {int(stdout.strip()) for _, stdout, _ in results}
    observed_pids = set()

    for directory in directories:
        active_record = json.loads((directory / "api_raw.log").read_text().split("|", 3)[3])
        pid = active_record["pid"]
        observed_pids.add(pid)
        assert directory.name.startswith(f"process-{pid}-")
        assert active_record == {"pid": pid, "sequence": 5, "payload": "x" * 600_000}
        assert (directory / "api.log").read_text().split("|", 4)[4] == f"request-{pid}\n"
        tool_record = json.loads((directory / "tools_raw.log").read_text().split("|", 3)[3])
        assert tool_record == {
            "tool": "read",
            "args": {"path": "input.txt"},
            "output": f"result-{pid}",
        }
        assert (directory / "tools.log").is_file()
        assert (directory / "root" / "errors.log").is_file()
        assert list(directory.rglob("*.tmp")) == []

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
