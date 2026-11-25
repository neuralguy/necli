import os
import sys
import time

import pytest

from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job Object lifecycle regression")
@pytest.mark.parametrize("stop_mode", ["timeout", "cancel"])
def test_parent_exit_cannot_leave_pipe_holding_descendant(tmp_path, stop_mode):
    """A child inherited output handles; tree ownership must outlive its shell."""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    marker = tmp_path / "child.pid"
    child_code = (
        "import os,time; "
        f"open(r'{marker}', 'w').write(str(os.getpid())); "
        "time.sleep(60)"
    )
    # Start-Process returns immediately, so PowerShell exits while Python keeps
    # inherited standard handles open. The Job Object must own both processes.
    command = (
        "$child = "
        f"Start-Process -FilePath '{sys.executable}' -PassThru -NoNewWindow "
        f"-ArgumentList @('-c', \"{child_code}\"); exit 0"
    )
    job_id = supervisor.start_background(
        command=command,
        cwd=str(tmp_path),
        env=dict(os.environ),
        timeout=0.5 if stop_mode == "timeout" else 30,
    )
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists(), "child did not start"

        if stop_mode == "cancel":
            supervisor.cancel_background(job_id=job_id)

        deadline = time.monotonic() + 8
        snapshot = supervisor.snapshot(job_id=job_id)
        while snapshot is not None and snapshot.status == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            snapshot = supervisor.snapshot(job_id=job_id)
        assert snapshot is not None
        assert snapshot.status == ("cancelled" if stop_mode == "cancel" else "timeout")
        with pytest.raises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
    finally:
        supervisor.close()
