import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

ROOT = Path(__file__).resolve().parents[2]


def test_root_help_does_not_build_interactive_dependencies(monkeypatch):
    import necli.cli as main
    from necli.bootstrap import terminal_root

    def forbidden():
        raise AssertionError("noninteractive commands must not construct terminal resources")

    monkeypatch.setattr(terminal_root, "build_terminal_invocation", forbidden)
    result = CliRunner().invoke(main.cli, ["cli", "--help"])
    assert result.exit_code == 0, result.output + repr(result.exception)
    assert "--api" in result.output


def test_terminal_invocations_are_owned_and_independent(monkeypatch, tmp_path):
    import necli.bootstrap.terminal_root as root

    invocation_a = root.build_terminal_invocation()
    invocation_b = root.build_terminal_invocation()
    assert invocation_a is not invocation_b
    assert invocation_a.launch is not invocation_b.launch


def test_confirmation_denies_without_tty(monkeypatch):
    from necli.core.models.permission import PermissionRequest, RiskAssessment
    from necli.interfaces.cli.commands import permission_prompt

    class Settings:
        def set_decision(self, **kwargs):
            raise AssertionError("headless confirmation must not grant permission")

    monkeypatch.setattr(permission_prompt, "_is_headless", lambda: True)
    policy = permission_prompt.TerminalPermissionConfirmation(
        permissions=Settings(), diagnostics=SimpleNamespace(record=lambda **kwargs: None)
    )
    decision = asyncio.run(
        policy.decide(
            request=PermissionRequest(operation="shell", risk=RiskAssessment(level="destructive"))
        )
    )
    assert not decision.allowed
    assert "TTY" in decision.reason


def test_confirmation_persists_only_through_supplied_settings(monkeypatch):
    from necli.core.models.permission import PermissionRequest, RiskAssessment
    from necli.interfaces.cli.commands import permission_prompt

    writes = []

    class Settings:
        def set_decision(self, **kwargs):
            writes.append(kwargs)

    monkeypatch.setattr(permission_prompt, "_is_headless", lambda: False)

    class Shell:
        async def run_overlay(self, overlay):
            return 1  # Approve for this session through the real overlay protocol.

    monkeypatch.setattr(permission_prompt, "get_shell", lambda: Shell())
    policy = permission_prompt.TerminalPermissionConfirmation(
        permissions=Settings(), diagnostics=SimpleNamespace(record=lambda **kwargs: None)
    )
    decision = asyncio.run(
        policy.decide(
            request=PermissionRequest(operation="shell", risk=RiskAssessment(level="moderate"))
        )
    )
    assert decision.allowed
    assert writes == [{"tool": "shell", "decision": "allow", "scope": "session"}]


def test_image_placeholder_highlighter_matches_real_images():
    from necli.interfaces.cli.ui.prompt import _ImageHighlighter

    assert _ImageHighlighter._PATTERN.findall("hello [image1], [image42]") == [
        "[image1]",
        "[image42]",
    ]
    assert not _ImageHighlighter._PATTERN.findall("[image0] [image-1]")


def test_invalid_provider_fails_cleanly_in_real_subprocess(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text('{"onboarded":true}')
    env = os.environ.copy()
    env.update(
        NECLI_HOME=str(home),
        NECLI_LOG_DIR=str(tmp_path / "logs"),
        PYTHONPATH=str(ROOT / "src"),
        LOGURU_AUTOINIT="0",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "necli", "cli", "--api", "nonexistent-provider"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert "nonexistent-provider" in proc.stdout
    assert "Traceback" not in proc.stderr
