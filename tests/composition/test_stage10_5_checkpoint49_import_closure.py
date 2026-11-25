from pathlib import Path
from types import SimpleNamespace

import pytest

import necli.bootstrap.run_tools as composition_tools
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry


class _Settings:
    def get(self, *, key, default=None):
        return default


@pytest.mark.parametrize("tool_name", ["plan", "poll", "skill", "shell"])
def test_builtin_handlers_use_run_dependencies_without_mutating_registry(monkeypatch, tmp_path, tool_name):
    """Every concrete builtin must bind only the collaborators supplied to this run."""

    def original_handler(*, call):
        """Return the unbound handler result"""
        return "unbound"

    registry = ToolRegistry()
    registry.register(
        tool=RegisteredTool(
            descriptor=ToolDescriptor(
                name=tool_name,
                description="test",
                input_schema={"type": "object"},
                policy=ToolPolicy(
                    allowed_modes=frozenset(AgentMode),
                    scheduling="parallel",
                    stream_phase="after_stream",
                ),
                category="test",
            ),
            handler=original_handler,
            permission_assessor=lambda *, call: None,
        )
    )

    calls = []
    plan = object()
    skills = object()
    background = object()
    interaction = object()
    cancellation = object()

    def tool_type(name):
        class StubTool:
            def __init__(self, **dependencies):
                calls.append((name, "init", dependencies))

            def execute(self, *args, **arguments):
                calls.append((name, "execute", {**arguments, "positional": args}))
                return "bound"

        return StubTool

    for name, cls in {
        "plan": "PlanTool",
        "poll": "PollTool",
        "skill": "SkillTool",
        "shell": "ShellTool",
    }.items():
        monkeypatch.setattr(composition_tools, cls, tool_type(name))

    factory = composition_tools.RegistryRunToolServicesFactory(
        registry=registry,
        settings=_Settings(),
        hooks=SimpleNamespace(),
        diagnostics=SimpleNamespace(),
        cancellation_factory=lambda: None,
        background_process_control=background,
    )
    context = SimpleNamespace(
        mode="agent",
        working_dir=str(tmp_path),
        permission_policy=None,
        event_handler=object(),
        plan_service=plan,
        skills=skills,
        tool_cancel_scope=cancellation,
    )
    run = factory(context=context, model=object(), interaction=interaction, background=False)
    bound = run.executor.registry.get(name=tool_name)
    call = object()
    bound.handler(call=call)
    assert registry.get(name=tool_name).handler is original_handler

    constructor_deps = calls[0][2]
    execute_deps = calls[1][2]
    if tool_name == "plan":
        assert execute_deps["positional"] == (call,)
    else:
        assert execute_deps["call"] is call
    if tool_name == "plan":
        assert constructor_deps == {"service": plan, "event_sink": context.event_handler}
    elif tool_name == "poll":
        assert constructor_deps == {"interaction_port": interaction}
    elif tool_name == "skill":
        assert constructor_deps == {"skill_service": skills}
    else:
        assert constructor_deps == {"background": background}
        assert execute_deps["cancel_source"] is cancellation
        assert execute_deps["working_directory"] == Path(tmp_path)


def test_process_initialization_registers_cleanup_without_resource(monkeypatch):
    """Unix-only resource support must not become mandatory for other platforms."""
    from necli.application.diagnostics import NullDiagnosticSink
    from necli.bootstrap import process
    from necli.interfaces.cli.ui.terminal_title import reset_terminal_title

    registered = []
    monkeypatch.setattr(process, "resource", None)
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(process, "_ignore_proxy_environment", lambda: None)
    monkeypatch.setattr(process.logging_service, "setup_logging", lambda: None)
    monkeypatch.setattr(process.logging_service, "info", lambda **kwargs: None)
    monkeypatch.setattr(
        process.atexit, "register", lambda *args, **kwargs: registered.append((args, kwargs))
    )
    process.initialize_process()
    assert len(registered) == 1
    assert registered[0][0] == (reset_terminal_title,)
    assert isinstance(registered[0][1]["diagnostics"], NullDiagnosticSink)
