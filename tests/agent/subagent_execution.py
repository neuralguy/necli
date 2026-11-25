from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from necli.application.agent.executor import execute_and_show_async
from necli.application.prompts.builder import PromptBuilder
from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.permission import PermissionDecision
from necli.core.models.prompts import PromptTemplates
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.subagent import TOOL, SubagentTool
from necli.resources.prompts import base
from tests.agent.explicit_services import make_run


async def execute_subagent(*, call, context, background=True, mode="agent"):
    """Execute a delegated registration through the real adapter"""
    if context.background_manager is None:
        context.background_manager = BackgroundSupervisor(event_sink=context.event_handler)

    if context.diagnostics is None:
        make_run(context=context, conversation=SimpleNamespace())

    supervisor = context.background_manager
    templates = PromptTemplates(
        role=base.ROLE,
        role_enforcement=base.ROLE_ENFORCEMENT,
        base=base.BASE,
        mode_planning=base.MODE_PLANNING,
        subagents_swarm=base.SUBAGENTS_SWARM,
        subagents_agent=base.SUBAGENTS_AGENT,
    )
    tool = SubagentTool(
        model=ModelSelection(provider_id="sample", model_id="stub-model"),
        working_directory=Path(context.working_dir),
        event_sink=context.event_handler,
        max_concurrency=context.subagent_max_concurrency,
        background_tasks=context.background_tasks,
        background=background,
        background_supervisor=supervisor,
        cancellation_factory=lambda: CancellationScope(processes=supervisor),
        provisioner=None,
        preset_service=SimpleNamespace(load=lambda *, name: None, list=lambda: []),
        scheduler=None,
        store_factory=None,
        model_access=None,
        routes=SimpleNamespace(
            effective_route=lambda **kwargs: SimpleNamespace(
                provider_id="sample", model_id="stub-model"
            )
        ),
        providers=None,
        prompt_assembler_factory=None,
        prompt_builder=PromptBuilder(templates=templates),
        build_system_extension=lambda **kwargs: (),
        catalog=context.tool_catalog,
        executor_factory=None,
        foreground_timeout_seconds=30.0,
        diagnostics=context.diagnostics,
        mode=mode,
    )
    registry = ToolRegistry()
    registry.register(tool=replace(TOOL, handler=tool.execute))
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)

    async def allow(*, request):
        """Approve the real delegated permission request"""
        return PermissionDecision(allowed=True)

    context.tool_executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        settings=settings,
        permission_policy=SimpleNamespace(decide=allow),
        event_sink=context.event_handler,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        diagnostics=context.diagnostics,
        cancellation_factory=lambda: CancellationScope(processes=supervisor),
        mode=AgentMode.SWARM if mode == "swarm" else AgentMode.AGENT,
        handler_context=lambda **kwargs: nullcontext(),
        bind_cancellation=lambda **kwargs: None,
    )
    results = await execute_and_show_async(
        calls=[call], event_handler=context.event_handler, context=context
    )
    return results[0]
