from __future__ import annotations

import os
import subprocess

from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.application.current import get_app_or_none


def editor_command() -> str:
    """Return the configured editor executable name"""
    default_editor = "nano"

    if os.name == "nt":
        default_editor = "notepad"

    return os.environ.get("EDITOR", default_editor)


async def open_in_editor(path: str) -> None:
    """Open one path in the external editor with terminal ownership restored"""
    editor = editor_command()

    def _spawn() -> None:
        """Run the configured editor as a blocking subprocess"""
        subprocess.run(args=[editor, path], check=False)

    app = get_app_or_none()

    if app is None or not app.is_running:
        _spawn()
        return

    await run_in_terminal(func=_spawn, in_executor=True)
