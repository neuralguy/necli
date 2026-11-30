from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from necli.application.agent.messages import prepare_tool_result
from necli.application.agent.subagents.roles import role_has_tool
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.model_access import ApplicationModelAccess
from necli.application.presets.service import AgentPresetService
from necli.application.tools.model_schemas import get_tool_schemas
from necli.application.workspace_context import get_working_dir
from necli.bootstrap.prompts import build_subagent_system_extension
from necli.bootstrap.run_tools import _handler_directory
from necli.bootstrap.workspace import create_workspace_provisioner
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolResult
from necli.core.ports.events import CompositeEventSink, NullEventSink
from necli.infrastructure.persistence.workflows import WorkflowRepository
from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository
from necli.infrastructure.subagents.progress import ProgressStoreFactory
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.infrastructure.tools.runtime.expand_result import ExpandResultTool
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.infrastructure.tools.shell import SUBAGENT_FOREGROUND_TIMEOUT_SECONDS, ShellTool
from necli.infrastructure.tools.skill_tool import SkillTool
from necli.infrastructure.tools.subagent import SubagentTool
from necli.infrastructure.tools.workflow import WorkflowTool


class _SubagentCatalog(RegistryToolCatalog):
    """Expose role-eligible agent schemas to the worker's planning loop"""

    def available_descriptor(self, *, tool: RegisteredTool, mode: AgentMode) -> ToolDescriptor | None:
        """Apply worker eligibility independently of the loop mode"""
        descriptor = tool.descriptor

        if not descriptor.policy.allowed_roles or descriptor.name in {"plan", "poll"} or descriptor.policy.delegation:
            return None

        return self._project_descriptor(tool=tool, mode=AgentMode.AGENT)

    def all_descriptors(self) -> tuple[ToolDescriptor, ...]:
        """List the effective worker descriptors rather than the canonical registrations"""
        return self.descriptors(mode=AgentMode.PLANNING)

    def get(self, *, name: str) -> ToolDescriptor | None:
        """Find a descriptor in the worker's effective catalog"""
        return next((desc for desc in self.all_descriptors() if desc.name == name), None)


class _RoleExecutor:
    """Reject unavailable tools at the child executor boundary as well as schema."""

    def __init__(self, *, delegate, catalog, role: str, preset=None):
        """Bind execution to the snapshotted role configuration"""
        self._delegate = delegate
        self._catalog = catalog
        self._role = role
        self._preset = preset

    async def execute(self, *, call: ToolCall, working_directory: Path) -> ToolResult:
        """Execute only configured tools available in the child catalog"""
        tool = self._catalog.registry.get(name=call.tool_name)

        if (
            tool is None
            or not role_has_tool(role=self._role, name=call.tool_name, preset=self._preset)
            or not self._catalog.is_enabled(name=call.tool_name)
            or self._catalog.available_descriptor(tool=tool, mode=AgentMode.PLANNING) is None
        ):
            return ToolResult(name=call.tool_name, status="error", output="Tool unavailable for subagent role", exit_code=1)

        if call.tool_name == "shell" and call.args.get("background"):
            return ToolResult(name="shell", status="error", output="Subagent shell cannot run in background", exit_code=1)

        return await self._delegate.execute(call=call, working_directory=working_directory)


def make_subagent_worker_resources(
    *, context, registry, settings, hooks, diagnostics,
    background_process_control, model_gateway, worker_event_sink=None,
):
    """Compose private role-restricted child tools and model access for a run."""
    if worker_event_sink is None:
        worker_event_sink = NullEventSink()

    child_catalog = _SubagentCatalog(registry=registry, settings=settings)
    model_access = ApplicationModelAccess(
        schema_provider=lambda *, mode: get_tool_schemas(
            catalog=child_catalog, mode=AgentMode(value=mode),
        ),
        gateway=model_gateway,
    )

    permission_policy = context.permission_policy

    def make_worker_executor(*, control, role, preset=None):
        """Build isolated handlers with the selected role settings"""
        # Never reuse the parent executor: its handlers capture the main
        # AgentContext (including its directory and cancellation scope).
        worker_registry = registry.copy()
        for registration in registry.values():
            descriptor = registration.descriptor
            if descriptor.policy.delegation or descriptor.name in {"plan", "poll"}:
                worker_registry.unregister(name=descriptor.name)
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
        if worker_registry.get(name="skill") is not None:
            worker_registry.register(tool=replace(
                worker_registry.get(name="skill"),
                handler=SkillTool(skill_service=context.skills).execute,
            ))
        cache = ResultCache()

        if worker_registry.get(name="expand_tool_result") is not None:
            worker_registry.register(tool=replace(
                worker_registry.get(name="expand_tool_result"),
                handler=ExpandResultTool(cache=cache).execute,
            ))

        def prepare_worker_result(*, result):
            """Prepare worker output using the worker-owned expansion cache"""
            prepare_tool_result(result=result, result_cache=cache)

            if result.status == "error":
                result.model_output = f"[error exit={result.exit_code}]\n{result.model_output}"

        worker_catalog = _SubagentCatalog(registry=worker_registry, settings=settings)
        worker_executor = RegistryToolExecutor(
            registry=worker_registry, catalog=worker_catalog,
            permission_policy=permission_policy, event_sink=worker_event_sink,
            hooks=hooks, diagnostics=diagnostics,
            cancellation_factory=lambda: control.cancel_scope,
            mode=AgentMode.PLANNING, handler_context=_handler_directory,
            bind_cancellation=lambda *, cancellation: None,
            prepare_result=prepare_worker_result,
            sandbox_workspace=Path(context.working_dir),
        )
        return _RoleExecutor(delegate=worker_executor, catalog=worker_catalog, role=role, preset=preset)

    return child_catalog, model_access, make_worker_executor


def make_subagent_handler_factory(
    *, registry, settings, hooks, diagnostics, cancellation_factory,
    background_process_control, model_gateway, model_routes, providers,
    prompt_assembler_factory, prompt_builder, scratch_root: Path, workflow_root: Path,
):
    """Bind delegations to explicit per-run context and isolated worker executors."""
    preset_service = AgentPresetService(repository=FilesystemAgentPresetRepository())
    store_factory = ProgressStoreFactory(root=scratch_root)
    provisioner = create_workspace_provisioner()
    workflows = WorkflowRepository(root=workflow_root)

    def factory(*, context, model, background):
        """Bind the delegation tool selected by the current mode"""
        child_catalog, model_access, make_worker_executor = make_subagent_worker_resources(
            context=context, registry=registry, settings=settings, hooks=hooks,
            diagnostics=diagnostics,
            background_process_control=background_process_control, model_gateway=model_gateway,
        )

        tool = SubagentTool(
            model=model, working_directory=Path(context.working_dir),
            event_sink=CompositeEventSink(sinks=(context.subagent_activity, context.event_handler)),
            save_run=context.save_subagent_run,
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
            diagnostics=diagnostics, mode=context.mode,
        )
        if context.mode == AgentMode.SWARM.value:
            return WorkflowTool(workers=tool, repository=workflows)

        return tool

    return factory
