from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid

import pytest


@pytest.fixture
def live_settings():
    if os.environ.get("NECLI_LIVE_TESTS") != "1":
        pytest.skip("Set NECLI_LIVE_TESTS=1 to allow real billable API requests")
    key = os.environ.get("NECLI_API_KEY", "").strip()
    if not key:
        pytest.fail("Set NECLI_API_KEY in the environment; never use the --key argument")
    return (
        os.environ.get("NECLI_LIVE_BASE_URL", "https://apihub.agnes-ai.com/v1").strip(),
        os.environ.get("NECLI_LIVE_MODEL", "agnes-2.5-flash").strip(),
    )


def _run_cli(*, tmp_path, base_url, model, prompt, allow_all=False, timeout=100):
    workdir = tmp_path / "workspace"
    workdir.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "NECLI_HOME": str(tmp_path / "home"),
        "NECLI_LOG_DIR": str(tmp_path / "logs"),
    }
    cmd = [
        sys.executable,
        "-m",
        "necli",
        "run",
        prompt,
        "--model",
        model,
        "--base-url",
        base_url,
        "--workdir",
        str(workdir),
        "--full-json",
        "--timeout",
        str(timeout),
    ]
    if allow_all:
        cmd.append("--allow-all")
    completed = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout + 15)
    # Don't print raw request headers, the environment or the API token on failure.
    if completed.returncode != 0:
        pytest.fail(
            f"Live necli run failed (exit={completed.returncode}): "
            + (completed.stderr + completed.stdout)[-2000:].replace(
                os.environ["NECLI_API_KEY"], "[REDACTED]"
            )
        )
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError:
        pytest.fail("Live necli did not return valid JSON (stdout redacted)")
    assert report.get("ok") is True
    return workdir, report


def test_live_streaming_simple_answer(tmp_path, live_settings):
    """Exercises real authorization, streaming, model selection, and terminal response."""
    base_url, model = live_settings
    marker = "NECLI_LIVE_" + uuid.uuid4().hex[:10]
    _workdir, report = _run_cli(
        tmp_path=tmp_path,
        base_url=base_url,
        model=model,
        prompt=f"Reply with exactly this marker, no tools: {marker}",
    )
    assert marker in report["text"], "Expected marker absent from the model's response"
    assert report["stats"]["model_calls"] >= 1


def test_live_tool_round_trip_opt_in(tmp_path, live_settings):
    """Billable, model-dependent tool E2E; disabled unless explicitly enabled.

    --allow-all permits shell and filesystem tools. Run only in an isolated
    disposable environment; the provider token is visible to the child process.
    """
    if os.environ.get("NECLI_LIVE_TOOL_TESTS") != "1":
        pytest.skip("Opt in to tool execution with NECLI_LIVE_TOOL_TESTS=1 in a sandbox")
    base_url, model = live_settings
    marker = "NECLI_TOOL_" + uuid.uuid4().hex[:10]
    workdir, report = _run_cli(
        tmp_path=tmp_path,
        base_url=base_url,
        model=model,
        allow_all=True,
        prompt=f"Use the create_file tool to create local file live_tool_test.txt containing exactly {marker}. "
        "After receiving the tool result, call finish with text DONE. Do not use a shell command.",
    )
    assert (workdir / "live_tool_test.txt").read_text().strip() == marker
    assert report["stats"]["tool_calls"] >= 1
    assert report["stats"]["model_calls"] >= 2
