from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from necli.bootstrap.interactive_bootstrap import initialize_state, resolve_startup
from necli.core.ports.update import UpdateService
from necli.interfaces.cli.commands.history_display import choose_history_start
from necli.interfaces.cli.commands.interactive import InteractiveInvocation
from necli.interfaces.cli.commands.terminal_runtime import run_terminal
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.onboarding_standalone import DirectOnboardingUi

if TYPE_CHECKING:
    from necli.bootstrap.interactive_bootstrap import TerminalBootstrap
    from necli.bootstrap.lifecycle import ApplicationLifecycle
    from necli.interfaces.cli.commands.terminal_runtime import TerminalCallbacks


def bind_interactive_invocation(
    *,
    bootstrap: TerminalBootstrap,
    lifecycle: ApplicationLifecycle,
    console,
    callbacks: TerminalCallbacks,
    make_shell: Callable,
    background_command: str,
    updates: UpdateService,
) -> InteractiveInvocation:
    """Return a Click invocation that forwards terminal inputs and owns rejection cleanup."""

    async def launch(*, model, workdir, resume, api_provider, resume_command):
        # The session scope must cover onboarding as well as the interactive loop:
        # both can read or persist language and UI configuration.
        with use_ui_settings(settings=bootstrap.settings):
            try:
                selection = await resolve_startup(
                    model=model,
                    workdir=workdir,
                    api_provider=api_provider,
                    console=console,
                    lifecycle=lifecycle,
                    bootstrap=bootstrap,
                    onboarding_ui=DirectOnboardingUi(),
                )
            except BaseException:
                await lifecycle.close()
                raise

            if selection is None:
                await lifecycle.close()
                return

            chosen_model, chosen_workdir = selection
            history_start = 0

            try:
                if resume:
                    history_start = await choose_history_start(sessions=bootstrap.container.session_service, session_id=resume)
            except BaseException:
                await lifecycle.close()
                raise

            # run_terminal owns shutdown once startup selection succeeds, including
            # the case where initialize_state rejects an invalid resume session.
            await run_terminal(
                model=chosen_model,
                workdir=chosen_workdir,
                resume=resume,
                console=console,
                callbacks=callbacks,
                background_command=background_command,
                resume_command=resume_command,
                lifecycle=lifecycle,
                initialize_state=partial(initialize_state, bootstrap=bootstrap),
                make_shell=make_shell,
                updates=updates,
                history_start=history_start,
            )

    return InteractiveInvocation(launch=launch)
