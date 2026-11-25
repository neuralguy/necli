import asyncio
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.telemetry import NullTelemetrySink, RunTelemetry
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.prompts.builder import PromptBuilder
from necli.application.skills.service import ActiveSkills, SkillService
from necli.bootstrap.container import ApplicationContainer
from necli.bootstrap.session import create_session_service
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.prompts import PromptTemplates
from necli.core.models.skills import SkillInfo
from necli.core.models.tools import ToolCall
from necli.core.ports.events import NullEventSink
from necli.infrastructure.configuration import paths as config_paths
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.skill_tool import TOOL as SKILL_TOOL
from necli.infrastructure.tools.skill_tool import SkillTool
from necli.resources.prompts import base


class RecordingSkillRepository:
    """Fake the skill repository port while recording keyword calls"""

    def __init__(self, *, skills: list[SkillInfo] | None = None) -> None:
        """Initialize the stored skills and the call recorder"""
        self.skills = list(skills or [])
        self.calls: list[str] = []

    def list(self):
        """List the stored skill summaries"""
        self.calls.append("list")

        return [
            type(
                "SkillSummary",
                (),
                {"name": skill.name, "description": skill.description, "path": str(skill.path)},
            )()
            for skill in self.skills
        ]

    def read(self, *, name: str) -> str:
        """Read one stored skill body"""
        self.calls.append(f"read:{name}")

        for skill in self.skills:
            if skill.name == name:
                return skill.body

        return ""

    def load(self, *, name: str) -> SkillInfo | None:
        """Load one stored skill by canonical name"""
        self.calls.append(f"load:{name}")

        for skill in self.skills:
            if skill.name == name.strip():
                return skill

        return None

    def create(self, *, name: str, description: str, body: str) -> SkillInfo:
        """Store and return a new skill"""
        self.calls.append(f"create:{name}")
        skill = SkillInfo(
            name=name, description=description, path=Path("/skills") / name, body=body
        )
        self.skills.append(skill)

        return skill

    def remove(self, *, name: str) -> bool:
        """Remove one stored user skill and report whether it existed"""
        self.calls.append(f"remove:{name}")

        for index, skill in enumerate(self.skills):
            if skill.name == name and skill.path.parent == Path("/skills"):
                del self.skills[index]

                return True

        return False

    def is_user(self, *, skill: SkillInfo) -> bool:
        """Report user-skill membership for stored skills"""
        self.calls.append(f"is_user:{skill.name}")

        return skill.path.parent == Path("/skills")


class RecordingLogger:
    """Record loguru-style calls without importing the project logging module"""

    def __init__(self) -> None:
        """Start with an empty call list"""
        self.calls: list[str] = []

    def record(self, *, level, event_name, message, values) -> None:
        """Record one diagnostic event"""
        self.calls.append((level, event_name, dict(values)))


class RecordingFormatter:
    """Record formatter calls with stable message text"""

    def format_skill_activation(self, *, name: str, body: str) -> str:
        """Format one activation message"""
        return f"ACTIVATED:{name}:{body}"

    def format_skill_deactivation(self, *, name: str) -> str:
        """Format one deactivation message"""
        return f"DEACTIVATED:{name}"


def _service(
    *, repository: RecordingSkillRepository | None = None, state=None, logger=None
) -> SkillService:
    """Build one service with the recording doubles"""

    if repository is None:
        repository = RecordingSkillRepository()

    return SkillService(
        repository=repository,
        formatter=RecordingFormatter(),
        state=state,
        diagnostics=logger or NullDiagnosticSink(),
    )


def test_skill_service_delegates_to_injected_repository() -> None:
    """Check delegation through keyword repository calls"""
    repository = RecordingSkillRepository()
    skill = SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    repository.skills.append(skill)
    service = _service(repository=repository)

    service.list()
    assert repository.calls[-1] == "list"

    assert service.read(name="probe") == "b"
    assert repository.calls[-1] == "read:probe"

    assert service.load(name="probe") is skill
    assert repository.calls[-1] == "load:probe"

    created = service.create(name="made", description="d", body="b")
    assert repository.calls[-1] == "create:made"
    assert created.name == "made"

    assert service.is_user(skill=created) is True
    assert repository.calls[-1] == "is_user:made"


def test_skill_service_state_defaults_when_injected_state_missing() -> None:
    """Check the explicit state branch and the default-state branch"""
    explicit = ActiveSkills()
    service = _service(state=explicit)

    assert service.state is explicit

    default = _service()

    assert isinstance(default.state, ActiveSkills)
    assert default.state is not explicit


def test_activate_queues_formatter_message_and_marks_active() -> None:
    """Check the queued model message path"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="body text")
    )
    service = _service(repository=repository)

    service.activate(name="probe")

    assert service.is_active(name="probe") is True
    assert service.consume_messages() == ["ACTIVATED:probe:body text"]
    assert service.consume_messages() == []


def test_activate_unknown_skill_queues_nothing() -> None:
    """Check an unknown skill name never queues a message"""
    logger = RecordingLogger()
    service = _service(logger=logger)

    service.activate(name="missing")

    assert service.is_active(name="missing") is False
    assert service.consume_messages() == []
    assert logger.calls == [("warning", "skill.activate.not_found", {"name": "missing"})]


def test_deactivate_queues_deactivation_message() -> None:
    """Check the deactivation message path"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    )
    service = _service(repository=repository)
    service.activate(name="probe")
    service.consume_messages()

    service.deactivate(name="probe")

    assert service.is_active(name="probe") is False
    assert service.consume_messages() == ["DEACTIVATED:probe"]


def test_remove_does_not_queue_deactivation_for_active_user_skill() -> None:
    """Check removal clears the active canonical name without queuing a message"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    )
    service = _service(repository=repository)
    service.activate(name="probe")
    service.consume_messages()

    assert service.remove(name="probe") is True

    assert service.is_active(name="probe") is False
    assert repository.calls[-1] == "remove:probe"
    assert service.consume_messages() == []


def test_remove_leaves_built_in_skill_untouched() -> None:
    """Check a built-in skill removal reports False and queues nothing"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="built-in", description="d", path=Path("/bundle/built-in"), body="b")
    )
    service = _service(repository=repository)

    assert service.remove(name="built-in") is False
    assert service.is_active(name="built-in") is False
    assert service.consume_messages() == []
    assert any(skill.name == "built-in" for skill in repository.skills)


def test_user_override_wins_over_built_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the user override and user-only delete against real directories"""
    bundled_dir = tmp_path / "skills" / "default"
    user_dir = tmp_path / "skills" / "user"
    bundled_dir.mkdir(parents=True)
    (bundled_dir / "probe").mkdir()
    (bundled_dir / "probe" / "SKILL.md").write_text(
        "---\nname: probe\ndescription: bundled\n---\n\nBundled body\n", encoding="utf-8"
    )
    user_dir.mkdir(parents=True)
    (user_dir / "probe").mkdir()
    (user_dir / "probe" / "SKILL.md").write_text(
        "---\nname: probe\ndescription: user\n---\n\nUser body\n", encoding="utf-8"
    )
    monkeypatch.setattr(config_paths, "USER_SKILLS_DIR", user_dir)
    repository = FilesystemSkillRepository()
    repository.bundled_dir = bundled_dir
    service = SkillService(
        repository=repository, formatter=RecordingFormatter(), diagnostics=NullDiagnosticSink()
    )

    loaded = service.load(name="probe")

    assert loaded is not None
    assert loaded.body == "User body"
    assert service.is_user(skill=loaded) is True

    assert service.remove(name="probe") is True
    assert not (user_dir / "probe").exists()

    fallback = service.load(name="probe")

    assert fallback is not None
    assert fallback.body == "Bundled body"
    assert service.is_user(skill=fallback) is False
    assert service.remove(name="probe") is False


def test_consume_messages_drains_once() -> None:
    """Check a single drain returns and clears queued messages"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    )
    service = _service(repository=repository)
    service.activate(name="probe")
    service.deactivate(name="probe")

    assert service.consume_messages() == ["ACTIVATED:probe:b", "DEACTIVATED:probe"]
    assert service.consume_messages() == []


def test_reset_clears_active_and_pending() -> None:
    """Check the new chat reset path"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    )
    service = _service(repository=repository)
    service.activate(name="probe")

    service.reset()

    assert service.is_active(name="probe") is False
    assert service.consume_messages() == []


def test_remove_preserves_pending_previous_activation() -> None:
    """Check removal clears only the active name while pending messages survive"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    )
    service = _service(repository=repository)
    service.activate(name="probe")

    assert service.remove(name="probe") is True

    assert service.is_active(name="probe") is False
    assert service.consume_messages() == ["ACTIVATED:probe:b"]


def test_two_runs_own_independent_activation_state() -> None:
    """Check independent run states never leak"""
    repository = RecordingSkillRepository()
    repository.skills.append(
        SkillInfo(name="probe", description="d", path=Path("/skills/probe"), body="b")
    )
    first = _service(repository=repository)
    second = _service(repository=repository)

    first.activate(name="probe")

    assert first.is_active(name="probe") is True
    assert second.is_active(name="probe") is False

    first.reset()

    assert first.is_active(name="probe") is False
    assert second.consume_messages() == []


def test_two_run_states_isolated_through_real_agent_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check independent AgentContext skills through real composed runs"""
    from necli.application.agent.context import get_current_context, use_agent_context
    from necli.resources.prompts.skills import format_skill_activation

    monkeypatch.setattr(config_paths, "USER_SKILLS_DIR", tmp_path / "skills")
    token_counter = LocalTokenCounter()
    session_service = create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=token_counter
    )
    registry = ToolRegistry()
    settings = type("Settings", (), {"get": lambda self, *, key, default=None: default})()
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        settings=settings,
        permission_policy=type(
            "Policy", (), {"decide": lambda self, *, request: PermissionDecision(allowed=True)}
        )(),
        event_sink=type("Sink", (), {"emit": lambda self, *, event: None})(),
        hooks=type("Hooks", (), {"run": lambda self, **kwargs: {}})(),
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=lambda: None,
        mode=AgentMode.AGENT,
        handler_context=lambda **kwargs: nullcontext(),
        bind_cancellation=lambda **kwargs: None,
    )
    diagnostics = NullDiagnosticSink()
    gateway = type(
        "Gateway",
        (),
        {
            "open": lambda self, *, selection: SimpleNamespace(
                capabilities=None,
                session=SimpleNamespace(
                    provider_id=selection.provider_id, model_id=selection.model_id
                ),
            )
        },
    )()
    runtime = AgentRuntime(
        model_gateway=gateway,
        background=BackgroundSupervisor(event_sink=NullEventSink()),
        event_sink=NullEventSink(),
        tool_catalog=catalog,
        tool_executor=executor,
        diagnostics=diagnostics,
        telemetry=RunTelemetry(sink=NullTelemetrySink()),
    )
    templates = PromptTemplates(
        role=base.ROLE,
        role_enforcement=base.ROLE_ENFORCEMENT,
        base=base.BASE,
        mode_planning=base.MODE_PLANNING,
        subagents_swarm=base.SUBAGENTS_SWARM,
        subagents_agent=base.SUBAGENTS_AGENT,
    )
    container = ApplicationContainer(
        runtime=runtime,
        session_service=session_service,
        skill_repository=FilesystemSkillRepository(),
        prompt_builder=PromptBuilder(templates=templates),
        prompt_assembler_factory=lambda **kwargs: None,
        run_tools=lambda **kwargs: None,
        conversation_factory=lambda **kwargs: None,
        hooks=None,
        token_counter=token_counter,
        session_notes=None,
        file_state=None,
    )
    first_run = container.create_agent_run(
        provider_id="test", model_id="test", display_name="test", working_directory=str(tmp_path)
    )
    second_run = container.create_agent_run(
        provider_id="test", model_id="test", display_name="test", working_directory=str(tmp_path)
    )
    first_run.context.skills.create(name="probe", description="d", body="Probe body")

    with use_agent_context(first_run.context):
        first_run.context.skills.activate(name="probe")
        assert get_current_context() is first_run.context
        assert first_run.context.skills.is_active(name="probe") is True

    with use_agent_context(second_run.context):
        assert second_run.context.skills is not first_run.context.skills
        assert second_run.context.skills.is_active(name="probe") is False

        second_run.context.skills.activate(name="probe")
        assert second_run.context.skills.consume_messages() == [
            format_skill_activation(name="probe", body="Probe body")
        ]

    assert first_run.context.skills.is_active(name="probe") is True
    assert first_run.context.skills.consume_messages() == [
        format_skill_activation(name="probe", body="Probe body")
    ]
    assert second_run.context.skills.consume_messages() == []


def test_skill_tool_registry_invocation_loads_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the actual registered tool invocation path"""
    user_dir = tmp_path / "skills" / "user"
    user_dir.mkdir(parents=True)
    (user_dir / "probe").mkdir()
    (user_dir / "probe" / "SKILL.md").write_text(
        "---\nname: probe\ndescription: bundled\n---\n\nProbe instructions\n", encoding="utf-8"
    )
    monkeypatch.setattr(config_paths, "USER_SKILLS_DIR", user_dir)
    registry = ToolRegistry()
    skill_tool = SkillTool(
        skill_service=SkillService(
            repository=FilesystemSkillRepository(),
            formatter=RecordingFormatter(),
            diagnostics=NullDiagnosticSink(),
        )
    )
    registry.register(tool=replace(SKILL_TOOL, handler=skill_tool.execute))
    settings = type("Settings", (), {"get": lambda self, *, key, default=None: default})()
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        settings=settings,
        permission_policy=type(
            "Policy",
            (),
            {
                "decide": lambda self, *, request: asyncio.sleep(
                    0, result=PermissionDecision(allowed=True)
                )
            },
        )(),
        event_sink=NullEventSink(),
        hooks=type("Hooks", (), {"run": lambda self, **kwargs: {}})(),
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=lambda: None,
        mode=AgentMode.AGENT,
        handler_context=lambda **kwargs: nullcontext(),
        bind_cancellation=lambda **kwargs: None,
    )
    result = asyncio.run(
        executor.execute(
            call=ToolCall(command="skill probe", tool_name="skill", args={"name": "probe"}),
            working_directory=tmp_path,
        )
    )

    assert result.status == "ok"
    assert result.exit_code == 0
    assert "Probe instructions" in result.output
    assert result.result_kind == "instructions"
    assert result.effects[0].kind == "read"

    missing = asyncio.run(
        executor.execute(
            call=ToolCall(command="skill absent", tool_name="skill", args={"name": "absent"}),
            working_directory=tmp_path,
        )
    )

    assert missing.status == "error"
    assert missing.exit_code == 1
