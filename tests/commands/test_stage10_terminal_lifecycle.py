import asyncio

import pytest

import necli.interfaces.cli.commands.interactive as interactive_command
import necli.interfaces.cli.commands.terminal_runtime as lifecycle_module


class FakeLifecycle:
    """Record lifecycle closure"""

    def __init__(self):
        """Initialize closure tracking"""
        self.closed = 0

    async def close(self):
        """Record lifecycle closure"""
        self.closed += 1

    def start_maintenance(self, *, provider_service, provider_ids, update_check):
        """Accept scheduled provider usage refreshes"""


def test_run_terminal_closes_lifecycle_when_initialization_fails(monkeypatch):
    """Close lifecycle-owned services when session initialization raises"""
    lifecycle = FakeLifecycle()

    def fail_initialization(**kwargs):
        """Raise before producing terminal state"""
        raise RuntimeError("session creation failed")

    with pytest.raises(RuntimeError, match="session creation failed"):
        asyncio.run(
            lifecycle_module.run_terminal(
                model="model",
                workdir="/tmp",
                resume=None,
                console=object(),
                callbacks=object(),
                background_command="background",
                resume_command="resume",
                lifecycle=lifecycle,
                initialize_state=fail_initialization,
                make_shell=lambda **kwargs: None,
                updates=object(),
            )
        )

    assert lifecycle.closed == 1


def test_interactive_closes_lifecycle_when_startup_resolution_raises():
    """The explicitly injected launch owns its lifecycle even if startup fails."""
    from click.testing import CliRunner

    from necli.interfaces.cli.commands.interactive import InteractiveInvocation

    lifecycle = FakeLifecycle()

    async def failing_launch(**kwargs):
        try:
            raise RuntimeError("startup failed")
        finally:
            await lifecycle.close()

    result = CliRunner().invoke(
        interactive_command.interactive, [], obj=InteractiveInvocation(launch=failing_launch)
    )
    assert isinstance(result.exception, RuntimeError)
    assert str(result.exception) == "startup failed"
    assert lifecycle.closed == 1
