from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


def create_run_presenter(*, state) -> RichAgentPresenter:
    """Create a presenter from the owned terminal state, with pre-shell fallback."""
    if state.agent_run is None or state.frontend_services is None:
        raise RuntimeError("Agent presentation requires an initialized frontend run")

    shell = state.shell
    if shell is not None:
        ui = shell.ui
    else:
        # Presentation before Shell startup can still receive non-interactive
        # status events without installing process-global settings.
        settings = state.frontend_services.settings
        ui = UiDependencies(
            settings=settings,
            localization=Localization(settings=settings),
            display=None,
        )

    return RichAgentPresenter(
        projection=state.projection,
        shell=shell,
        ui=ui,
        processes=state.agent_run.runtime.background,
        mascot_hooks=getattr(state, "mascot_hooks", None),
    )
