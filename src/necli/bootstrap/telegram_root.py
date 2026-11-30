import asyncio
import signal
from contextlib import AsyncExitStack, ExitStack
from pathlib import Path

from necli.application.agent.interactive_lifecycle import LiveDelivery
from necli.application.agent.interactive_services import recorded_continuation
from necli.application.agent.main_lifecycle import start_working_round
from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.application.tools.service import ToolService
from necli.bootstrap.headless_root import create_runtime_composition
from necli.bootstrap.telegram_frontend import create_telegram_frontend, create_telegram_pool
from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.interfaces.telegram.session import TelegramSession
from necli.resources.prompts.session import COMPRESS_PROMPT


async def _serve_telegram(*, workdir: Path) -> None:
    """Compose one live run with Telegram as its only frontend"""
    composition = create_runtime_composition(settings=SettingsAdapter())
    container = composition.container
    providers = composition.provider_bundle.providers
    settings = composition.settings
    lifecycle = composition.lifecycle

    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(lifecycle.close)
        lifecycle.initialize_data()
        provider_id = settings.get(key="active_api", default="")
        provider = providers.get_provider(provider_id=provider_id)
        model_id = settings.get(key="active_api_model", default="")

        if provider is None or not model_id or not provider.enabled:
            raise ValueError("No active API model configured. Select a provider and model before starting Telegram")

        model = next((item for item in provider.models if item.model_id == model_id), None)
        display_name = model_id

        if model is not None:
            display_name = model.display_name

        run = container.create_agent_run(
            provider_id=provider_id, model_id=model_id, display_name=display_name,
            working_directory=str(workdir), session=container.session_service.create(working_dir=str(workdir)),
            api_session=composition.make_api_session(provider_id=provider_id, model_id=model_id),
            delivery=LiveDelivery(), continuation=recorded_continuation,
            working_round=start_working_round, background=True,
            subagent_max_concurrency=settings.get(key="subagent.max_concurrency", default=30),
        )
        cleanup.push_async_callback(run.close)
        lifecycle.attach_runtime(runtime=run.runtime)
        services = container.frontend_services(
            agent_run=run, providers=providers,
            tools=ToolService(catalog=container.runtime.tool_catalog, settings=settings),
            integrations=lifecycle.integrations, settings=settings, permissions=composition.permissions,
            invalidate_model_callback=composition.provider_bundle.registry.invalidate_provider_instances,
        )
        pool = create_telegram_pool(settings=settings, diagnostics=services.diagnostics, workdir=str(workdir))
        frontend = create_telegram_frontend(
            services=services, diagnostics=services.diagnostics, user_prompts=composition.user_prompts,
            pool=pool, desktop_control=False, shell_processes=container.run_tools.background_process_control,
        )
        cleanup.push_async_callback(frontend.close)

        async def generate_compression(*, compress_prompt: str, action: str) -> tuple[str, str]:
            """Generate a summary using the currently selected model routes"""
            return await composition.make_helpers(session=run.conversation.session).compress_history(
                compress_prompt=compress_prompt, action=action,
            )

        maintenance = FrontendMaintenanceService(
            session_service=services.sessions, recap_generator=composition.make_helpers(session=run.conversation.session).recap,
            compression_generator=generate_compression, compression_prompt=COMPRESS_PROMPT,
        )
        await lifecycle.start()
        session = TelegramSession(
            run=run, services=services, maintenance=maintenance, bridge=frontend.bridge,
            presenter=frontend.presenter, poll=frontend.poll, permission_policy=frontend.permission_policy,
        )
        await session.serve()


async def _run_until_signal(*, workdir: Path) -> None:
    """Turn process signals into cooperative shutdown of the polling service"""
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    stopping = False

    def stop(signum, frame) -> None:
        """Request cleanup once for interrupt and termination signals"""
        nonlocal stopping

        if not stopping:
            stopping = True
            loop.call_soon_threadsafe(task.cancel)

    with ExitStack() as cleanup:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handler = signal.signal(signalnum=signum, handler=stop)
            cleanup.callback(signal.signal, signum, previous_handler)

        try:
            await _serve_telegram(workdir=workdir)
        except asyncio.CancelledError:
            if not stopping:
                raise


def start_telegram(*, workdir: Path) -> None:
    """Run the standalone Telegram service in its own event loop"""
    asyncio.run(main=_run_until_signal(workdir=workdir))
