import asyncio
from functools import partial
from pathlib import Path

from necli.bootstrap.messenger_root import run_until_signal, serve_messenger
from necli.bootstrap.telegram_frontend import create_telegram_frontend, create_telegram_pool
from necli.interfaces.telegram.session import TelegramSession


def _telegram_session(*, run, services, maintenance, composition, workdir, cleanup) -> TelegramSession:
    """Compose the Telegram transport and its standalone session"""
    pool = create_telegram_pool(settings=services.settings, diagnostics=services.diagnostics, workdir=str(workdir))
    frontend = create_telegram_frontend(
        services=services, diagnostics=services.diagnostics, user_prompts=composition.user_prompts,
        pool=pool, desktop_control=False, shell_processes=composition.container.run_tools.background_process_control,
    )
    cleanup.push_async_callback(frontend.close)
    return TelegramSession(
        run=run, services=services, maintenance=maintenance, bridge=frontend.bridge,
        presenter=frontend.presenter, poll=frontend.poll, permission_policy=frontend.permission_policy,
    )


async def _serve_telegram(*, workdir: Path) -> None:
    """Run Telegram over one composed messenger session"""
    await serve_messenger(workdir=workdir, name="Telegram", make_session=_telegram_session)


def start_telegram(*, workdir: Path) -> None:
    """Run the standalone Telegram service in its own event loop"""
    asyncio.run(main=run_until_signal(serve=partial(_serve_telegram, workdir=workdir)))
