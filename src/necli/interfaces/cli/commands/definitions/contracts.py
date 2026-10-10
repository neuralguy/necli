from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from necli.application.frontend.dependencies import FrontendServices
    from necli.application.sessions.session import Session
    from necli.application.skills.service import SkillService
    from necli.interfaces.cli.commands.menus.insights import InsightsTasks
    from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
    from necli.interfaces.cli.ui.shell import Shell


@dataclass
class SlashResult:
    """Store state transitions requested by one slash command"""

    do_new: bool = False
    do_branch: bool = False
    do_reflect: bool = False
    mentor: object | None = None
    mentor_action: str | None = None
    mentor_text: str = ""
    switch_session: str | None = None
    do_compress: bool = False
    do_commit: bool = False
    commit_hint: str = ""
    poke_question: str | None = None
    switch_api: str | None = None
    switch_api_model: str | None = None
    tg_toggle: bool | None = None


@dataclass(frozen=True)
class CommandContext:
    """Provide current session, model, arguments, and services to a command"""

    command_name: str
    model: str
    session: Session
    skills: SkillService
    rest: str
    tool_service: object
    integration_service: object
    services: FrontendServices
    shell: Shell
    actions: dict[str, Callable[..., Awaitable[SlashResult]]]
    insights_tasks: InsightsTasks | None = None
    insights_generate: Callable[..., Awaitable[dict]] | None = None
    settings_action: Callable[[], Awaitable[None]] | None = None
    telegram_bridge: object | None = None
    projection: CliAgentProjection | None = None


@dataclass(frozen=True)
class CommandDefinition:
    """Bind a registered command's metadata to its invocation handler"""

    name: str
    category: str
    desc_key: str
    handler: Callable[[CommandContext], Awaitable[SlashResult]]
    args_hint: str = ""
    completable: bool = True
    action: bool = False
    immediate: bool = False
