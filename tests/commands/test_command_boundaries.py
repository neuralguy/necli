import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from necli.application.model_routes import ModelRoute
from necli.application.workspace_context import get_working_dir, resolve_path, use_working_dir
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands import permission_prompt, slash_handler
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


@pytest.mark.parametrize("choice,scope", [(1, "session"), (2, "process"), (3, "forever")])
def test_permission_persistence_targets_only_supplied_store(monkeypatch, choice, scope, bound_ui_settings):
    saved_a, saved_b = [], []

    async def pick(**kwargs):
        return choice

    monkeypatch.setattr(
        permission_prompt, "get_shell", lambda: SimpleNamespace(run_overlay=lambda overlay: pick())
    )
    req = PermissionRequest(operation="shell", risk=RiskAssessment(level="high"))
    a = SimpleNamespace(set_decision=lambda **kw: saved_a.append(kw))
    b = SimpleNamespace(set_decision=lambda **kw: saved_b.append(kw))
    params = dict(request=req, emoji="", label="shell", color_role="warning", preview="")
    assert asyncio.run(permission_prompt._ask_menu(**params, permissions=a)) is True
    assert saved_a == [{"tool": "shell", "decision": "allow", "scope": scope}]
    assert saved_b == []
    assert asyncio.run(permission_prompt._ask_menu(**params, permissions=b)) is True
    assert saved_b == saved_a


def test_working_directories_are_isolated_between_async_tasks(tmp_path):
    async def task(path):
        with use_working_dir(str(path)):
            await asyncio.sleep(0)
            return get_working_dir(), resolve_path("sample.txt")

    one, two = (tmp_path / "one"), (tmp_path / "two")
    one.mkdir()
    two.mkdir()

    async def run():
        return await asyncio.gather(task(one), task(two))

    first, second = asyncio.run(run())
    assert first == (str(one), one / "sample.txt")
    assert second == (str(two), two / "sample.txt")


def test_reflect_helper_uses_injected_model_factory_and_permission_policy(monkeypatch):
    invocations, created, closed = [], [], []

    @contextmanager
    def activated():
        yield

    async def execute(*, request):
        invocations.append(request)
        return SimpleNamespace(text="ok")

    async def close():
        closed.append("closed")

    main_run = SimpleNamespace(
        model=SimpleNamespace(provider_id="main", model_id="main-model"),
        context=object(),
        runtime=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        conversation=SimpleNamespace(activate=activated, session=object()),
        execute=execute,
    )
    helper_run = SimpleNamespace(
        context=object(),
        conversation=SimpleNamespace(activate=activated),
        execute=execute,
        close=close,
    )
    factory_calls = []
    helper_sessions = []

    def make_api_session(**kwargs):
        factory_calls.append(kwargs)
        session = SimpleNamespace()
        helper_sessions.append(session)
        return session

    def create_agent_run(**kwargs):
        created.append(kwargs)
        return helper_run

    route = ModelRoute(provider_id="helper", model_id="helper-model")
    routes = SimpleNamespace(
        action_uses_helper=lambda **kw: True,
        effective_action_route=lambda **kw: route,
    )
    settings = SimpleNamespace(get=lambda **kwargs: kwargs["default"])
    confirmation = object()
    interaction = object()
    state = SimpleNamespace(
        msg_num=0,
        session=SimpleNamespace(
            add_system_message=lambda **kw: None,
            add_runtime_event=lambda **kw: None,
        ),
        cur_model="main-model",
        agent_run=main_run,
        frontend_services=SimpleNamespace(
            settings=settings, sessions=object(), create_agent_run=create_agent_run,
            diagnostics=main_run.runtime.diagnostics,
        ),
        model_routes=routes,
        make_api_session=make_api_session,
        permission_policy=confirmation,
        interaction_port=interaction,
        projection=CliAgentProjection(),
        mode_state={"mode": "agent"},
        workdir="/tmp",
        telegram_bridge=None,
        shell=None,
        interrupt_controller=object(),
        last_elapsed=None,
    )

    async def interrupt(**kwargs):
        await kwargs["coroutine"]
        return 0.1, False

    monkeypatch.setattr(slash_handler, "create_run_presenter", lambda **kwargs: object())
    monkeypatch.setattr(slash_handler, "_run_with_interrupt", interrupt)
    monkeypatch.setattr(slash_handler, "restore_api_session_history", lambda **kwargs: 0)
    monkeypatch.setattr(slash_handler, "_print_response_separator", lambda **kwargs: None)
    asyncio.run(slash_handler._handle_reflect(state=state))
    assert factory_calls == [{"provider_id": "helper", "model_id": "helper-model"}]
    assert created[0]["api_session"] is helper_sessions[0]
    assert created[0]["permission_policy"] is confirmation
    assert created[0]["interaction_port"] is interaction
    assert created[0]["working_directory"] == "/tmp"
    assert len(invocations) == 1
    assert closed == ["closed"]


def test_reflect_fail_closed_without_composed_helper_factory(monkeypatch, bound_ui_settings):
    created = []
    state = SimpleNamespace(
        msg_num=0,
        session=SimpleNamespace(
            add_system_message=lambda **kw: None,
            add_runtime_event=lambda **kw: None,
        ),
        cur_model="main-model",
        agent_run=SimpleNamespace(
            model=SimpleNamespace(provider_id="main", model_id="main-model"),
            context=object(),
        ),
        frontend_services=SimpleNamespace(
            settings=SimpleNamespace(get=lambda **kw: None),
            diagnostics=SimpleNamespace(record=lambda **kw: None),
        ),
        model_routes=SimpleNamespace(
            action_uses_helper=lambda **kw: True,
            effective_action_route=lambda **kw: ModelRoute(provider_id="helper", model_id="m"),
        ),
        make_api_session=None,
        projection=CliAgentProjection(),
        shell=None,
    )
    monkeypatch.setattr(slash_handler, "create_run_presenter", lambda **kwargs: object())
    monkeypatch.setattr(
        slash_handler, "_print", lambda *args, **kwargs: created.append(kwargs["renderable"])
    )
    monkeypatch.setattr(slash_handler, "_print_response_separator", lambda **kw: None)
    asyncio.run(slash_handler._handle_reflect(state=state))
    assert any("not composed" in msg for msg in created)


def test_status_provider_and_context_are_scoped(monkeypatch):
    from necli.interfaces.cli.commands import git_status

    captured = []
    commands = []
    monkeypatch.setattr(git_status, "_git_section", lambda **kwargs: "")
    monkeypatch.setattr(
        git_status, "progress_bar", lambda **kwargs: (captured.append(kwargs), "BAR")[1]
    )

    def make_state(pid, mid, context):
        model = SimpleNamespace(model_id=mid, context_window=context)
        provider = SimpleNamespace(
            models=[model],
            authenticated=True,
            descriptor=SimpleNamespace(
                capabilities=SimpleNamespace(usage_reporting=False, composite=True)
            ),
        )
        service = SimpleNamespace(
            get_provider=lambda **kwargs: provider,
            execute=lambda *, command: (commands.append(command), 12.5)[1],
            routers=lambda: [{"id": mid, "routes": []}],
        )
        settings = SimpleNamespace(
            get=lambda *, key, default=None: {
                "active_api": pid,
                "active_api_model": mid,
                "symbols.separator": " · ",
                "symbols.status_prefix": "",
                "symbols.provider": "⌁",
            }.get(key, default)
        )
        session = SimpleNamespace(
            message_count=0,
            input_tokens=0,
            subagent_input_tokens=0,
            output_tokens=0,
            subagent_output_tokens=0,
            context_tokens=100,
            cache_read_tokens=0,
            subagent_cache_read_tokens=0,
            subagent_cost=0,
            total_cost=0,
        )
        return SimpleNamespace(
            session=session,
            mascot_hooks=None,
            cur_model=mid,
            mode_state={"mode": "agent"},
            workdir="/tmp",
            frontend_services=SimpleNamespace(
                settings=settings,
                providers=service,
                diagnostics=SimpleNamespace(record=lambda **kw: None),
            ),
        )

    git_status.build_status_line(make_state("first", "f", 2048))
    git_status.build_status_line(make_state("second", "s", 8192))
    assert [item["total"] for item in captured] == [2048, 8192]
    assert [(item.provider_id, item.action) for item in commands] == [
        ("first", "router_balance"),
        ("second", "router_balance"),
    ]
