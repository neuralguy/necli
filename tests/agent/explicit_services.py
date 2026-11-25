from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.headless_services import CallbackDelivery, unrecorded_continuation
from necli.application.agent.runner import AgentRun
from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.telemetry import NullTelemetrySink, RunTelemetry
from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_invocation import ApplicationModelConversation, ModelInvocationService
from necli.application.planning.service import PlanService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.tools.model_schemas import model_tool_schemas
from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.prompts import PromptTemplates
from necli.core.models.providers import ModelCapabilities
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.persistence.plans import MarkdownPlanRepository
from necli.infrastructure.tools.finish import TOOL as FINISH_TOOL, execute_finish
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.subagent import TOOL as SUBAGENT_TOOL
from necli.resources.prompts import base


class MemoryCache:
    """Store complete outputs within one test run"""

    def __init__(self):
        """Initialize isolated output storage"""
        self.outputs = {}

    def close(self):
        """Release cached outputs at the owner boundary"""
        self.outputs.clear()

    def store(self, *, text):
        """Assign a stable identifier to an output"""
        result_id = str(len(self.outputs))
        self.outputs[result_id] = text
        return result_id

    def get(self, *, result_id):
        """Read an output by identifier"""
        return self.outputs.get(result_id)


class TestCatalog:
    """Expose canonical descriptors to the real loop"""

    __test__ = False

    def __init__(self):
        """Initialize descriptors used by agent tests"""
        self.tools = {"finish": FINISH_TOOL.descriptor, "subagent": SUBAGENT_TOOL.descriptor}

        for name in ("shell", "read", "grep", "create_file", "patch_file"):
            self.tools[name] = ToolDescriptor(
                name=name,
                description="Test tool",
                input_schema={"type": "object", "properties": {}},
                category="test",
                policy=ToolPolicy(
                    allowed_modes=frozenset(AgentMode),
                    scheduling="parallel_safe",
                    stream_phase="inline",
                ),
            )

    def get(self, *, name):
        """Read a canonical descriptor"""
        return self.tools.get(name)

    def descriptors(self, *, mode):
        """Return descriptors for a requested mode"""
        return tuple(tool for tool in self.tools.values() if mode in tool.policy.allowed_modes)

    def all_descriptors(self):
        """Return every canonical descriptor"""
        return tuple(self.tools.values())


class UnusedExecutor:
    """Reject unexpected execution in tests that inject batch execution"""

    async def execute(self, *, call, working_directory):
        """Execute turn completion and reject unexpected work tools"""
        if call.tool_name == "finish":
            return execute_finish(call=call)

        raise AssertionError(f"Unexpected execution of {call.tool_name} in {working_directory}")


def make_conversation(*, provider_id="sample", model_id="sample"):
    """Construct the real model adapter without composition helpers"""
    gateway = SimpleNamespace(
        open=lambda *, selection: SimpleNamespace(capabilities=ModelCapabilities())
    )
    session = ApiSession(provider_id=provider_id, model_id=model_id, gateway=gateway)
    invoker = ModelInvocationService(
        session=session,
        diagnostics=NullDiagnosticSink(),
        cache=MemoryCache(),
        read_images=lambda **kwargs: [],
        sanitize=lambda *, text: text,
        prune_options=lambda **kwargs: {},
    )
    return ApplicationModelConversation(
        session=session,
        invoker=invoker,
        schema_provider=lambda *, descriptors: model_tool_schemas(descriptors=descriptors),
    )


def make_run(
    *,
    context,
    conversation,
    session=None,
    delivery=None,
    continuation=None,
    working_round=None,
    background=False,
    hooks=None,
    run_tools=None,
    model_gateway=None,
    session_service=None,
):
    """Construct the established run and runtime with explicit dependencies"""
    model = ModelSelection(provider_id="sample", model_id="sample", display_name="sample")

    if not hasattr(conversation, "selection"):
        conversation.selection = model

    if not hasattr(conversation, "session"):
        conversation.session = SimpleNamespace(provider_id="sample", model_id="sample")

    if not hasattr(conversation, "activate"):
        conversation.activate = nullcontext

    if delivery is None:
        delivery = CallbackDelivery()

    if continuation is None:
        continuation = unrecorded_continuation

    if hooks is None:
        hooks = SimpleNamespace(run=lambda **kwargs: {})

    if context.tool_catalog is None:
        context.tool_catalog = TestCatalog()

    if context.tool_executor is None:
        context.tool_executor = UnusedExecutor()

    if context.result_cache is None:
        context.result_cache = MemoryCache()

    if context.diagnostics is None:
        context.diagnostics = NullDiagnosticSink()

    if context.file_state is None:
        context.file_state = SimpleNamespace(
            capture=lambda *, working_dir, paths: dict.fromkeys(paths)
        )

    if context.token_counter is None:
        context.token_counter = SimpleNamespace(count=lambda *, text, model="": len(text.split()))

    if context.session_notes is None:
        context.session_notes = SimpleNamespace(read=lambda *, session_dir: "")

    if context.prompt_assembler is None:
        context.prompt_assembler = PromptContextAssembler(
            working_directory=lambda directory: directory,
            git_branch=lambda directory: "",
            platform_text=lambda: "test",
            project_instructions=lambda directory: "",
            user_role=lambda: None,
            skills=lambda: [],
            mcp_tools=lambda: [],
            clock=lambda: datetime(year=2026, month=10, day=7),
        )

    if context.plan_service is None:
        context.plan_service = PlanService(
            repository=MarkdownPlanRepository(directory=Path(context.effective_plan_dir))
        )

    if context.prompt_builder is None:
        context.prompt_builder = PromptBuilder(
            templates=PromptTemplates(
                role=base.ROLE,
                role_enforcement=base.ROLE_ENFORCEMENT,
                base=base.BASE,
                mode_planning=base.MODE_PLANNING,
                subagents_swarm=base.SUBAGENTS_SWARM,
                subagents_agent=base.SUBAGENTS_AGENT,
            )
        )

    if run_tools is None:

        def run_tools(**kwargs):
            """Build fixture services from the supplied context"""
            return RunToolServices(catalog=context.tool_catalog, executor=context.tool_executor)

    runtime = AgentRuntime(
        model_gateway=model_gateway,
        background=BackgroundSupervisor(event_sink=context.event_handler),
        event_sink=context.event_handler,
        tool_catalog=context.tool_catalog,
        tool_executor=context.tool_executor,
        diagnostics=context.diagnostics,
        telemetry=RunTelemetry(sink=NullTelemetrySink()),
    )
    run = AgentRun(
        runtime=runtime,
        model=model,
        working_directory=Path(context.working_dir),
        conversation=conversation,
        session=session,
        session_service=session_service,
        delivery=delivery,
        continuation=continuation,
        working_round=working_round,
        background=background,
        hooks=hooks,
        result_cache=context.result_cache,
        token_counter=context.token_counter,
        session_notes=context.session_notes,
        file_state=context.file_state,
        prompt_assembler=context.prompt_assembler,
        prompt_builder=context.prompt_builder,
        run_tools=run_tools,
        plan_service=context.plan_service,
        permission_policy=context.permission_policy,
        subagent_max_concurrency=context.subagent_max_concurrency,
    )
    run.context = context
    return run
