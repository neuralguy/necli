from __future__ import annotations

from dataclasses import replace
from copy import deepcopy
from pathlib import Path

from necli.infrastructure.subagents.progress import ProgressStoreFactory
from necli.application.workspace_context import get_working_dir
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.skills.subagent_instructions import format_subagent_instructions
from necli.application.agent.subagents.roles import role_has_tool
from necli.application.model_access import ApplicationModelAccess
from necli.application.presets.service import AgentPresetService
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.resources.prompts.subagents import build_subagent_system_extension
from necli.infrastructure.tools.memory_tool import MemoryTool
from necli.infrastructure.tools.shell import ShellTool, SUBAGENT_FOREGROUND_TIMEOUT_SECONDS
from necli.infrastructure.tools.skill_tool import SkillTool
from necli.infrastructure.tools.subagent import SubagentTool
from necli.application.tools.model_schemas import get_tool_schemas
from necli.bootstrap.run_tools import _handler_directory
from necli.bootstrap.workspace import create_workspace_provisioner


class _SubagentCatalog:
    """Expose role-eligible tool descriptors independently of interactive mode.

    Subagents run a planning *loop*, but need agent-mode file/shell tools.
    The legacy planning-mode catalog silently excluded those tools.
    """

    def __init__(self, *, registry, settings):
        self.registry = registry
        self.settings = settings

    def descriptors(self, *, mode):
        selected = []
        disabled = self.settings.get(key="disabled_tools", default=[])
        for tool in self.registry.values():
            desc = tool.descriptor
            if not desc.policy.allowed_roles or desc.name in {"plan", "poll", "subagent"}:
                continue
            if desc.name in disabled and not desc.policy.always_enabled:
                continue
            if tool.available is not None and not tool.available():
                continue
            schema = tool.mode_schema(mode=AgentMode.AGENT.value) if tool.mode_schema else desc.input_schema
            selected.append(replace(desc, input_schema=deepcopy(dict(schema))))
        return tuple(selected)

    def all_descriptors(self):
        return self.descriptors(mode=AgentMode.PLANNING)

    def get(self, *, name):
        return next((desc for desc in self.all_descriptors() if desc.name == name), None)


class _RoleExecutor:
    """Reject unavailable tools at the child executor boundary as well as schema."""

    def __init__(self, *, delegate, catalog, role: str):
        self._delegate = delegate
        self._catalog = catalog
        self._role = role

    async def execute(self, *, call: ToolCall, working_directory: Path) -> ToolResult:
        allowed = {
            descriptor.name for descriptor in self._catalog.descriptors(mode=AgentMode.PLANNING)
            if role_has_tool(role=self._role, name=descriptor.name)
        }
        if call.tool_name not in allowed:
            return ToolResult(name=call.tool_name, status="error", output="Tool unavailable for subagent role", exit_code=1)
        if call.tool_name == "shell" and call.args.get("background"):
            return ToolResult(name="shell", status="error", output="Subagent shell cannot run in background", exit_code=1)
        return await self._delegate.execute(call=call, working_directory=working_directory)


def make_subagent_worker_resources(
    *, context, registry, settings, hooks, diagnostics, memory_repository,
    background_process_control, model_gateway, worker_event_sink=None,
):
    """Compose private role-restricted child tools and model access for a run."""
    child_catalog = _SubagentCatalog(registry=registry, settings=settings)
    model_access = ApplicationModelAccess(
        schema_provider=lambda *, mode: get_tool_schemas(
            catalog=child_catalog, mode=AgentMode(value=mode),
        ),
        gateway=model_gateway,
    )

    def make_worker_executor(*, control, role):
        # Never reuse the parent executor: its handlers capture the main
        # AgentContext (including its directory and cancellation scope).
        worker_registry = registry.copy()
        for excluded in ("subagent", "plan", "poll"):
            worker_registry.unregister(name=excluded)
        if worker_registry.get(name="shell") is not None:
            shell = ShellTool(
                background=background_process_control,
                foreground_timeout_seconds=SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
            )
            worker_registry.register(tool=replace(
                worker_registry.get(name="shell"),
                handler=lambda *, call: shell.execute(
                    call=call, working_directory=Path(get_working_dir()),
                    cancel_source=control.cancel_scope,
                ),
            ))
        if worker_registry.get(name="memory") is not None:
            memory = MemoryTool(repository=memory_repository)
            worker_registry.register(tool=replace(
                worker_registry.get(name="memory"),
                handler=lambda *, call: memory.execute(
                    call=call, working_directory=Path(get_working_dir()),
                ),
            ))
        if worker_registry.get(name="skill") is not None:
            worker_registry.register(tool=replace(
                worker_registry.get(name="skill"),
                handler=SkillTool(skill_service=context.skills).execute,
            ))
        worker_catalog = _SubagentCatalog(registry=worker_registry, settings=settings)
        worker_executor = RegistryToolExecutor(
            registry=worker_registry, catalog=worker_catalog, settings=settings,
            permission_policy=context.permission_policy, event_sink=worker_event_sink or context.event_handler,
            hooks=hooks, diagnostics=diagnostics,
            cancellation_factory=lambda: control.cancel_scope,
            mode=AgentMode.PLANNING, handler_context=_handler_directory,
            bind_cancellation=lambda *, cancellation: None,
        )
        return _RoleExecutor(delegate=worker_executor, catalog=worker_catalog, role=role)

    return child_catalog, model_access, make_worker_executor


def configure_subagent_skill(*, context, model, providers, model_routes, preset_service) -> None:
    """Bind an up-to-date, mode-specific skill view to this agent run."""
    if context.skills is None or context.mode not in {"agent", "swarm"}:
        return

    def render(skill):
        enabled_models = []
        for provider in providers.list_providers():
            if not provider.enabled:
                continue
            for available in provider.models:
                if providers.resolve_model(query=available.model_id) == (available.provider_id, available.model_id):
                    enabled_models.append(available.model_id)
        helper_route = model_routes.effective_route(
            kind="helper", main_provider=model.provider_id, main_model=model.model_id,
        )
        roles = [(preset.name, preset.description) for preset in preset_service.list()
                 if preset.name not in {"scout", "implement", "verify", "merge"}
                 and getattr(preset, "base", "implement") in {"scout", "implement", "verify"}]
        variant = skill.path / f"{context.mode}.md"
        template = variant.read_text(encoding="utf-8") if variant.is_file() else skill.body
        return format_subagent_instructions(
            template=template, models=enabled_models, roles=roles,
            helper_model=helper_route.model_id, main_model=model.model_id,
            custom_roles_supported=True,
        )
    context.skills.configure_subagents(mode=context.mode, renderer=render)


def make_subagent_handler_factory(
    *, registry, settings, hooks, diagnostics, cancellation_factory, memory_repository,
    background_process_control, model_gateway, model_routes, providers,
    prompt_assembler_factory, prompt_builder, scratch_root: Path,
):
    """Bind delegations to explicit per-run context and isolated worker executors."""
    preset_service = AgentPresetService(repository=FilesystemAgentPresetRepository())
    store_factory = ProgressStoreFactory(root=scratch_root)
    provisioner = create_workspace_provisioner()

    def factory(*, context, model, catalog, executor, background):
        configure_subagent_skill(
            context=context, model=model, providers=providers,
            model_routes=model_routes, preset_service=preset_service,
        )
        child_catalog, model_access, make_worker_executor = make_subagent_worker_resources(
            context=context, registry=registry, settings=settings, hooks=hooks,
            diagnostics=diagnostics, memory_repository=memory_repository,
            background_process_control=background_process_control, model_gateway=model_gateway,
        )

        tool = SubagentTool(
            model=model, working_directory=Path(context.working_dir),
            event_sink=context.event_handler,
            max_concurrency=context.subagent_max_concurrency,
            background_tasks=context.background_tasks, background=background,
            background_supervisor=context.background_manager,
            cancellation_factory=cancellation_factory,
            provisioner=provisioner, preset_service=preset_service,
            scheduler=SubagentScheduler(), store_factory=store_factory,
            model_access=model_access, routes=model_routes, providers=providers,
            prompt_assembler_factory=prompt_assembler_factory,
            prompt_builder=prompt_builder,
            build_system_extension=build_subagent_system_extension,
            catalog=child_catalog, executor_factory=make_worker_executor,
            foreground_timeout_seconds=SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
            diagnostics=diagnostics, mode=context.mode, skill_service=context.skills,
        )
        return tool.execute

    return factory
