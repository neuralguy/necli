from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.application.agent.context import AgentContext
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_invocation import ModelInvocationService
from necli.bootstrap.context_pruning import make_prune_options
from necli.bootstrap.session import create_session_service
from necli.bootstrap.subagents import _RoleExecutor, _SubagentCatalog, make_subagent_handler_factory
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.core.models.subagents import SubagentResult
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from tests.application.test_model_invocation import FakeConversation, FakeGateway
from necli.core.models.streaming import Completed, TextDelta


class Settings:
    def __init__(self, **options):
        self.options = options

    def get(self, *, key, default=None):
        return self.options.get(key, default)


class Cancellation:
    def cancel(self):
        pass

    def bind_job(self, *, job_id):
        pass

    def clear_job(self, *, job_id):
        pass


def test_prune_profiles_respect_provider_capabilities_and_feature_settings():
    session = SimpleNamespace(messages=[])
    policy = make_prune_options(
        settings=Settings(
            autoprune_tool_folding_mode="no_cache",
            autoprune_no_cache_tool_fold_rounds=3,
            autoprune_file_dedup=False,
            autoprune_context_compaction=False,
        ),
        session=session,
    )
    cached = policy(capabilities=ModelCapabilities(prompt_cache=PromptCacheCapability.EXPLICIT))
    uncached = policy(capabilities=ModelCapabilities(prompt_cache=PromptCacheCapability.NONE))
    assert cached == {}
    assert uncached["tool_fold_rounds"] == 3
    assert uncached["age_eviction"] is False
    assert not uncached["enable_range_dedup"]
    assert (
        make_prune_options(settings=Settings(autoprune_enabled=False), session=session)(
            capabilities=None
        )
        == {}
    )


def test_pruning_avoids_aging_small_cached_conversations():
    session = SimpleNamespace(messages=[SimpleNamespace(content="short prompt")])
    policy = make_prune_options(
        settings=Settings(
            autoprune_min_context_tokens=100,
            autoprune_tool_folding=False,
        ),
        session=session,
    )
    assert policy(capabilities=ModelCapabilities())["age_eviction"] is False
    session.messages.append(SimpleNamespace(content="lots of context" * 100))
    assert policy(capabilities=ModelCapabilities())["age_eviction"] is True


def test_model_round_records_messages_and_requests_usage_with_pruning_policy():
    gateway = FakeGateway()
    session = ApiSession(provider_id="offline", model_id="fake", gateway=gateway)
    cfg = Settings(autoprune_tool_folding=False, autoprune_context_compaction=False)
    pruner = make_prune_options(settings=cfg, session=session)
    reply = asyncio.run(
        ModelInvocationService(
            session=session,
            diagnostics=NullDiagnosticSink(),
            cache=ResultCache(),
            read_images=lambda **kw: [],
            sanitize=lambda *, text: text,
            prune_options=pruner,
        ).send(text="hello fake model")
    )
    assert reply["raw_text"] == "answer"
    assert [item.content for item in session.messages] == ["hello fake model", "answer"]
    assert gateway.conversation.request.bill_usage is True


def test_subagent_catalog_exposes_agent_tools_in_planning_loop():
    registry = create_builtin_tool_registry()
    catalog = _SubagentCatalog(registry=registry, settings=Settings())
    available = {item.name for item in catalog.descriptors(mode=AgentMode.PLANNING)}
    assert "shell" in available
    assert "read" in available
    assert "create_file" in available
    assert not {"plan", "poll", "subagent"} & available
    restricted = _SubagentCatalog(registry=registry, settings=Settings(disabled_tools=["shell"]))
    assert "shell" not in {item.name for item in restricted.descriptors(mode=AgentMode.PLANNING)}


def test_role_executor_enforces_role_permissions_and_foreground_shell(tmp_path):
    class Delegate:
        async def execute(self, *, call, working_directory):
            return ToolResult(name=call.tool_name, status="ok", output="delegated")

    catalog = _SubagentCatalog(registry=create_builtin_tool_registry(), settings=Settings())
    scout = _RoleExecutor(delegate=Delegate(), catalog=catalog, role="scout")
    verifier = _RoleExecutor(delegate=Delegate(), catalog=catalog, role="verify")
    implementer = _RoleExecutor(delegate=Delegate(), catalog=catalog, role="implement")

    async def check():
        shell = ToolCall(command="echo hello", tool_name="shell", args={"command": "echo hello"})
        write = ToolCall(command="", tool_name="create_file", args={"path": "x", "content": "y"})
        assert (await scout.execute(call=shell, working_directory=tmp_path)).status == "error"
        assert (await verifier.execute(call=write, working_directory=tmp_path)).status == "error"
        assert (await implementer.execute(call=write, working_directory=tmp_path)).status == "ok"
        assert (
            await implementer.execute(
                call=ToolCall(
                    command="", tool_name="shell", args={"command": "echo x", "background": True}
                ),
                working_directory=tmp_path,
            )
        ).status == "error"

    asyncio.run(check())


def test_subagent_handler_executes_in_worker_directory(monkeypatch, tmp_path):
    """Execute a delegated shell call in its isolated worker directory"""
    from necli.infrastructure.tools.shell import ShellTool

    observed = []
    routes_seen = []
    cancellation = Cancellation()

    def effective_route(*, kind, main_provider, main_model):
        """Resolve the helper route to the selected main model"""
        routes_seen.append((kind, main_provider, main_model))
        return SimpleNamespace(provider_id=main_provider, model_id=main_model)

    def fake_shell(self, *, call, working_directory, cancel_source):
        observed.append((str(working_directory), cancel_source))
        return ToolResult(name="shell", status="ok", output="fake shell completed")

    monkeypatch.setattr(ShellTool, "execute", fake_shell)
    events = NullEventSink()

    class Permission:
        async def decide(self, *, request):
            return SimpleNamespace(allowed=True)

    hooks = SimpleNamespace(run=lambda **kwargs: {})
    diagnostics = NullDiagnosticSink()
    registry = create_builtin_tool_registry()
    settings = Settings()
    factory = make_subagent_handler_factory(
        registry=registry,
        settings=settings,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=Cancellation,
        background_process_control=SimpleNamespace(),
        model_gateway=SimpleNamespace(),
        model_routes=SimpleNamespace(effective_route=effective_route),
        providers=SimpleNamespace(get_provider=lambda **kw: None),
        prompt_assembler_factory=lambda **kw: None,
        prompt_builder=SimpleNamespace(),
        scratch_root=tmp_path / "scratch",
    )
    context = AgentContext(
        working_dir=str(tmp_path),
        event_handler=events,
        subagent_max_concurrency=2,
        background_tasks=set(),
        background_manager=SimpleNamespace(),
        permission_policy=Permission(),
        skills=None,
        mode="agent",
    )

    async def fake_run(self, *, tasks):
        assert len(tasks) == 1
        control = SimpleNamespace(cancel_scope=cancellation)
        executor = self._executor_factory(control=control, role="implement")
        cwd = tmp_path / "isolated"
        cwd.mkdir(exist_ok=True)
        result = await executor.execute(
            call=ToolCall(command="echo fake", tool_name="shell", args={"command": "echo fake"}),
            working_directory=cwd,
        )
        assert result.status == "ok", result.output
        return [SubagentResult(task_index=0, response="worker result")]

    monkeypatch.setattr(SubagentOrchestrator, "run", fake_run)
    handler = factory(
        context=context,
        model=ModelSelection(provider_id="offline", model_id="fake"),
        catalog=_SubagentCatalog(registry=registry, settings=settings),
        executor=None,
        background=False,
    )
    outcome = asyncio.run(
        handler(
            call=ToolCall(
                command="",
                tool_name="subagent",
                args={
                    "label": "isolated task",
                    "prompt": "do the isolated thing",
                    "role": "implement",
                    "acceptance": ["The change is applied"],
                },
            )
        )
    )
    assert outcome.status == "ok"
    assert "worker result" in outcome.output
    assert routes_seen == [("helper", "offline", "fake")]
    assert observed[0][0] == str(tmp_path / "isolated")
    assert observed[0][1] is cancellation


def test_real_delegated_model_loop_completes_with_offline_gateway(tmp_path):
    """Run the real scheduler, progress store, model access and loop offline"""
    gateway = FakeGateway()
    class ScoutConversation(FakeConversation):
        async def events(self, *, request):
            self.request = request
            answer = "FINDINGS\nsample.py - relevant file\nIMPORTS\nsample.py - none"
            yield TextDelta(text=answer)
            yield Completed(message=None, metadata={"text": answer, "raw_text": answer, "usage": {"input": 2}})

    gateway.conversation = ScoutConversation()
    registry = create_builtin_tool_registry()
    factory = make_subagent_handler_factory(
        registry=registry,
        settings=Settings(),
        hooks=SimpleNamespace(run=lambda **kw: {}),
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=Cancellation,
        background_process_control=SimpleNamespace(),
        model_gateway=gateway,
        model_routes=SimpleNamespace(effective_route=lambda **kw: SimpleNamespace(provider_id="offline", model_id="fake")),
        providers=SimpleNamespace(get_provider=lambda **kw: None),
        prompt_assembler_factory=lambda **kw: SimpleNamespace(
            assemble_subagent=lambda **args: "offline system instructions"
        ),
        prompt_builder=SimpleNamespace(build=lambda *, context: str(context)),
        scratch_root=tmp_path / "scratch",
    )
    context = AgentContext(
        working_dir=str(tmp_path),
        event_handler=NullEventSink(),
        subagent_max_concurrency=1,
        background_tasks=set(),
        background_manager=SimpleNamespace(),
        permission_policy=SimpleNamespace(),
        skills=None,
        mode="agent",
    )
    handler = factory(
        context=context,
        model=ModelSelection(provider_id="offline", model_id="fake"),
        catalog=_SubagentCatalog(registry=registry, settings=Settings()),
        executor=None,
        background=False,
    )
    result = asyncio.run(
        handler(
            call=ToolCall(
                command="",
                tool_name="subagent",
                args={
                    "label": "research",
                    "prompt": "give answer",
                    "role": "scout",
                },
            )
        )
    )
    assert result.status == "ok", result.output
    assert "FINDINGS" in result.output
    assert len(list((tmp_path / "scratch").glob("*/progress.md"))) == 1
    assert gateway.conversation.request.bill_usage is False
    tool_names = {
        schema["function"]["name"]
        for schema in gateway.conversation.request.metadata["provider_tools"]
    }
    assert "read" in tool_names
    assert "shell" not in tool_names  # scout is not allowed arbitrary commands
    assert "create_file" not in tool_names


def test_run_tools_registration_uses_real_subagent_handler(tmp_path):
    """Bind the real subagent handler alongside the session repository"""
    from necli.bootstrap.run_tools import RegistryRunToolServicesFactory

    registry = create_builtin_tool_registry()
    settings = Settings()
    hooks = SimpleNamespace(run=lambda **args: {})
    diagnostics = NullDiagnosticSink()
    handlers = make_subagent_handler_factory(
        registry=registry,
        settings=settings,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=Cancellation,
        background_process_control=SimpleNamespace(),
        model_gateway=FakeGateway(),
        model_routes=SimpleNamespace(),
        providers=SimpleNamespace(),
        prompt_assembler_factory=lambda **args: None,
        prompt_builder=SimpleNamespace(),
        scratch_root=tmp_path / "scratch",
    )
    sessions = create_session_service(
        root=tmp_path / "sessions",
        pricing=ModelPricingCatalog(),
        token_counter=LocalTokenCounter(),
    )
    factory = RegistryRunToolServicesFactory(
        registry=registry,
        settings=settings,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=Cancellation,
        session_repository=sessions.repository,
        background_process_control=SimpleNamespace(),
        subagent_handler_factory=handlers,
    )
    context = AgentContext(
        working_dir=str(tmp_path),
        mode="agent",
        event_handler=NullEventSink(),
        plan_service=SimpleNamespace(),
        permission_policy=SimpleNamespace(),
        skills=SimpleNamespace(configure_subagents=lambda **kw: None),
    )
    services = factory(
        context=context,
        model=ModelSelection(provider_id="offline", model_id="fake"),
        interaction=None,
        background=False,
    )
    assert services.executor.registry.get(name="subagent") is not None
    from necli.infrastructure.tools.subagent import execute_unbound_subagent

    assert services.executor.registry.get(name="subagent").handler != execute_unbound_subagent
    assert registry.get(name="subagent").handler == execute_unbound_subagent
    # The copied registry, not the shared builtin registry, owns the binding.
    assert services.executor.registry is not registry


def test_onboarding_activates_default_provider_with_provider_service(monkeypatch):
    """The old local name shadowed the service with a tuple and crashed CLI."""
    from necli.interfaces.cli.commands import onboarding

    seen = []
    provider = SimpleNamespace(descriptor=SimpleNamespace(id="offline"))
    service = SimpleNamespace(list_providers=lambda: (provider,))
    monkeypatch.setattr(onboarding, "_activate_provider", lambda **kw: seen.append(kw))
    settings = Settings(active_api="")
    onboarding._ensure_default_provider(providers=service, settings=settings)
    assert seen == [{"provider_id": "offline", "providers": service, "settings": settings}]
