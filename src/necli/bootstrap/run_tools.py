from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.messages import prepare_tool_result
from necli.application.workspace_context import use_working_dir
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolResult
from necli.core.ports.cancellation import CancellationSourceFactory
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.hooks import HookPort
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.plan import PlanTool
from necli.infrastructure.tools.poll import PollTool
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.runtime.expand_result import ExpandResultTool
from necli.infrastructure.tools.search_sessions import SearchSessionsTool
from necli.infrastructure.tools.shell import ShellTool
from necli.infrastructure.tools.skill_tool import SkillTool
from necli.infrastructure.tools.tasks import TasksTool
from necli.infrastructure.tools.telegram_send import create_telegram_send_tool

if TYPE_CHECKING:
    from necli.core.ports.background import BackgroundProcessControl
    from necli.core.ports.interaction import FileDeliveryPort, UserInteractionPort
    from necli.core.ports.session import SessionRepository


@contextmanager
def _handler_directory(*, working_directory: Path, cancellation):
    """Give legacy filesystem handlers their turn-scoped directory only."""
    with use_working_dir(path=str(working_directory)):
        yield


class RegistryRunToolServicesFactory:
    """Bind turn-local stateful handlers to a private copy of registrations."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        settings: SettingsPort,
        hooks: HookPort,
        diagnostics: DiagnosticSink,
        cancellation_factory: CancellationSourceFactory,
        session_repository: SessionRepository | None = None,
        background_process_control: BackgroundProcessControl | None = None,
        subagent_handler_factory: Callable | None = None,
    ) -> None:
        self.registry = registry
        self.settings = settings
        self.hooks = hooks
        self.diagnostics = diagnostics
        self.cancellation_factory = cancellation_factory
        self.session_repository = session_repository
        self.background_process_control = background_process_control
        self.subagent_handler_factory = subagent_handler_factory

    def __call__(self, *, context, model, interaction: UserInteractionPort | None, background: bool, file_delivery: FileDeliveryPort | None = None) -> RunToolServices:
        """Produce independent executor/catalog registrations for current run state."""
        registry = self.registry.copy()

        if file_delivery is not None and file_delivery.can_send_files():
            registry.register(tool=create_telegram_send_tool(delivery=file_delivery))

        mode = AgentMode(value=context.mode)
        catalog = RegistryToolCatalog(registry=registry, settings=self.settings, turn_mode=mode)
        executor = RegistryToolExecutor(
            registry=registry,
            catalog=catalog,
            permission_policy=context.permission_policy,
            event_sink=context.event_handler,
            hooks=self.hooks,
            diagnostics=self.diagnostics,
            cancellation_factory=self.cancellation_factory,
            mode=mode,
            handler_context=_handler_directory,
            bind_cancellation=lambda *, cancellation: setattr(context, "tool_cancel_scope", cancellation),
            prepare_result=lambda *, result: prepare_tool_result(result=result, result_cache=context.result_cache),
        )

        def bind(name: str, handler: Callable) -> None:
            original = registry.get(name=name)
            if original is not None:
                registry.register(tool=replace(original, handler=handler))

        if registry.get(name="compress_history") is not None:
            compressor = getattr(context, "history_compressor", None)

            if compressor is None:
                registry.unregister(name="compress_history")
            else:
                async def compress_history(*, call):
                    """Run conversation maintenance without ending the active turn"""
                    summary = await compressor(text=call.args["text"])

                    if summary is None:
                        return ToolResult(name=call.tool_name, status="error", output="History was not compressed", exit_code=1, command=call.command)

                    return ToolResult(name=call.tool_name, status="ok", output="History compressed successfully. Continue the current task", command=call.command)

                bind(name="compress_history", handler=compress_history)

        if registry.get(name="expand_tool_result") is not None:
            bind("expand_tool_result", ExpandResultTool(cache=context.result_cache).execute)

        if registry.get(name="plan") is not None:
            if context.plan_service is None:
                raise RuntimeError("plan tool requires an injected run-owned plan service")

            plan = PlanTool(service=context.plan_service, event_sink=context.event_handler)
            bind("plan", lambda *, call: plan.execute(call))

        if registry.get(name="poll") is not None and interaction is not None:

            bind("poll", PollTool(interaction_port=interaction).execute)

        if registry.get(name="skill") is not None:
            if getattr(context, "skills", None) is None:
                raise RuntimeError("skill tool requires an injected skill service")

            bind("skill", SkillTool(skill_service=context.skills).execute)

        if registry.get(name="search_sessions") is not None:
            if self.session_repository is None:
                raise RuntimeError("search_sessions tool requires an injected session repository")

            search = SearchSessionsTool(repository=self.session_repository)
            bind(name="search_sessions", handler=lambda *, call: search.execute(
                call=call, exclude_session_id=context.session_id,
            ))

        if registry.get(name="shell") is not None:
            if self.background_process_control is None:
                raise RuntimeError("shell tool requires an injected background process controller")

            shell = ShellTool(background=self.background_process_control)
            bind("shell", lambda *, call: shell.execute(
                call=call, working_directory=Path(context.working_dir), cancel_source=context.tool_cancel_scope,
            ))

        if registry.get(name="tasks") is not None:
            if self.background_process_control is None:
                raise RuntimeError("tasks tool requires an injected background process controller")

            bind("tasks", TasksTool(background=self.background_process_control, subagents=context.subagent_activity).execute)

        delegation_name = {AgentMode.AGENT: "subagent", AgentMode.SWARM: "workflow"}.get(mode)
        delegation = registry.get(name=delegation_name)
        if delegation is not None:
            if self.subagent_handler_factory is None:
                raise RuntimeError(f"{delegation_name} tool requires an explicitly composed handler factory")
            tool = self.subagent_handler_factory(context=context, model=model, background=background)
            if mode == AgentMode.SWARM:
                registry.register(tool=replace(delegation, handler=tool.execute, prepare=tool.prepare))
            else:
                bind(delegation_name, tool.execute)

        return RunToolServices(catalog=catalog, executor=executor)
