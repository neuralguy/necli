import ast
import inspect
import sys
from collections.abc import Mapping
from dataclasses import FrozenInstanceError, fields
from pathlib import Path
from typing import get_type_hints

import pytest

from necli.application.agent.dependencies import RunToolServices, RunToolServicesFactory
from necli.application.frontend.dependencies import AgentRunFactory, FrontendServices
from necli.core.models.agent_events import (
    AgentNotice,
    SubagentFinished,
    SubagentRunStarted,
    ToolCommandReceived,
    ToolFinished,
)
from necli.core.models.background import BackgroundJobSnapshot
from necli.core.models.events import BackgroundJobEvent
from necli.core.models.git import GitFile, GitSnapshot, LineStats
from necli.core.models.primitives import JsonValue
from necli.core.models.subagents import SubagentResult
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.background import BackgroundManager, BackgroundProcessControl
from necli.core.ports.cancellation import CancellationSource, SubagentControlPort
from necli.core.ports.frontend_settings import DisplaySettings, PermissionSettings, PinnedSessions
from necli.core.ports.git import GitRepository
from necli.core.ports.result_cache import ResultCachePort
from necli.core.ports.session_notes import SessionNotesRepository
from necli.core.ports.settings import SettingsPort
from necli.core.ports.subagents import SubagentStoreFactory
from necli.core.ports.tokens import TokenCounter
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.user_prompts import UserPromptRepository
from necli.core.ports.workspace import FileStateReader


def test_tool_contract_signatures() -> None:
    """Check descriptor lookup and keyword-only execution"""
    assert get_type_hints(obj=ToolCatalog.get)["return"] == ToolDescriptor | None
    assert list(inspect.signature(obj=ToolCatalog.all_descriptors).parameters) == ["self"]

    for method in (ToolCatalog.get, ToolCatalog.descriptors, ToolExecutor.execute):
        parameters = list(inspect.signature(obj=method).parameters.values())[1:]
        assert all(parameter.kind == inspect.Parameter.KEYWORD_ONLY for parameter in parameters)

    assert inspect.iscoroutinefunction(obj=ToolExecutor.execute)


def test_narrow_port_signatures() -> None:
    """Check required infrastructure boundary arguments"""
    expected = (
        (SettingsPort.get, ["self", "key", "default"]),
        (SettingsPort.set_value, ["self", "key", "value"]),
        (TokenCounter.count, ["self", "text", "model"]),
        (ResultCachePort.store, ["self", "text"]),
        (ResultCachePort.get, ["self", "result_id"]),
        (SessionNotesRepository.read, ["self", "session_dir"]),
        (FileStateReader.capture, ["self", "working_dir", "paths"]),
        (CancellationSource.bind_job, ["self", "job_id"]),
        (SubagentStoreFactory.__call__, ["self", "run_id"]),
    )

    for method, names in expected:
        signature = inspect.signature(obj=method)
        assert list(signature.parameters) == names
        assert all(
            signature.parameters[name].kind == inspect.Parameter.KEYWORD_ONLY for name in names[1:]
        )

    assert (
        get_type_hints(obj=FileStateReader.capture)["return"] == dict[str, tuple[float, int] | None]
    )


def test_background_completion_surface() -> None:
    """Check actual completion and external work methods"""
    assert {name for name in vars(BackgroundManager) if not name.startswith("_")} == {
        "running",
        "drain",
        "register_event_loop",
        "get_finish_event",
        "clear_finish_event",
        "has_pending_finished",
        "register_external_work",
        "finish_external_work",
        "publish_external_result",
        "bind_event_sink",
        "discard_delivery",
        "close",
    }
    assert (
        inspect.signature(obj=BackgroundManager.clear_finish_event).parameters["force"].default
        is False
    )
    assert list(inspect.signature(obj=BackgroundProcessControl.snapshot_job_output).parameters) == [
        "self",
        "job_id",
        "max_chars",
    ]
    assert "process" not in get_type_hints(obj=BackgroundManager)


def test_snapshot_is_immutable_and_neutral() -> None:
    """Check background snapshots contain no runtime objects"""
    snapshot = BackgroundJobSnapshot(
        id="bg-1",
        command="true",
        cwd="/work",
        source_tool_call_id="call-1",
        status="done",
        output="",
        exit_code=0,
        started_at=1.0,
        finished_at=2.0,
        delivered=False,
        revision=1,
        cancel_requested=False,
        deliver_result=True,
        visible=True,
        timeout=3600,
    )
    event = BackgroundJobEvent(kind="updated", job=snapshot)
    assert event.job is snapshot
    assert get_type_hints(obj=BackgroundJobEvent)["job"] is BackgroundJobSnapshot
    assert set(get_type_hints(obj=BackgroundJobSnapshot).values()) <= {str, int, float, bool}

    with pytest.raises(expected_exception=FrozenInstanceError):
        snapshot.status = "running"


def test_event_contracts() -> None:
    """Check notice values and neutral subagent controls"""
    assert get_type_hints(obj=AgentNotice)["parameters"] == Mapping[str, JsonValue]
    assert get_type_hints(obj=SubagentRunStarted)["controls"] == tuple[SubagentControlPort, ...]
    assert get_type_hints(obj=SubagentFinished)["result"] == SubagentResult | None
    assert get_type_hints(obj=ToolFinished)["elapsed_seconds"] is float
    assert inspect.signature(obj=ToolCommandReceived).parameters["outcome"].default == "received"


def test_run_tool_factory_contract() -> None:
    """Check exact per-turn construction inputs"""
    assert [item.name for item in fields(class_or_instance=RunToolServices)] == [
        "catalog",
        "executor",
    ]
    signature = inspect.signature(obj=RunToolServicesFactory.__call__)
    assert list(signature.parameters) == ["self", "context", "model", "interaction", "background"]
    assert get_type_hints(obj=RunToolServicesFactory.__call__)["return"] is RunToolServices
    assert all(item.kw_only for item in fields(class_or_instance=RunToolServices))


def test_frontend_bundle_contract() -> None:
    """Check required typed frontend service fields"""
    bundle_fields = fields(class_or_instance=FrontendServices)
    assert [item.name for item in bundle_fields] == [
        "providers",
        "model_stats",
        "diagnostics",
        "git",
        "tools",
        "sessions",
        "runtime",
        "integrations",
        "settings",
        "background",
        "create_agent_run",
        "pinned",
        "permissions",
        "presets",
    ]
    assert all(item.kw_only for item in bundle_fields)
    assert object not in get_type_hints(obj=FrontendServices).values()
    signature = inspect.signature(obj=AgentRunFactory.__call__)
    assert "tool_registry" not in signature.parameters
    assert "integration_service" not in signature.parameters
    assert "session_service" not in signature.parameters
    assert all(
        item.kind == inspect.Parameter.KEYWORD_ONLY
        for name, item in signature.parameters.items()
        if name != "self"
    )


def test_frontend_specific_contracts() -> None:
    """Check verified configuration and Git menu APIs"""
    assert list(inspect.signature(obj=PinnedSessions.toggle).parameters) == ["self", "sid"]
    assert list(inspect.signature(obj=PermissionSettings.set_decision).parameters) == [
        "self",
        "tool",
        "decision",
        "scope",
    ]
    assert list(inspect.signature(obj=DisplaySettings.set_full_blocks).parameters) == [
        "self",
        "compact",
        "blocks",
    ]
    assert list(inspect.signature(obj=UserPromptRepository.create_user_prompt).parameters) == [
        "self",
        "name",
        "text",
    ]
    assert list(inspect.signature(obj=GitRepository.file_diff).parameters) == [
        "self",
        "workdir",
        "file",
        "offset",
        "limit",
    ]
    snapshot = GitSnapshot(
        root="/work",
        branch="main",
        files=[
            GitFile(path="a", stats=LineStats(added=2)),
            GitFile(path="b", stats=LineStats(deleted=3)),
        ],
    )
    assert snapshot.total == LineStats(added=2, deleted=3)


def test_core_and_bundle_import_boundaries() -> None:
    """Check direct contract imports respect logical ownership"""
    source_root = Path(__file__).resolve().parents[2] / "src"
    paths = list((source_root / "necli" / "core").rglob("*.py"))
    paths.extend(
        [
            source_root / "necli" / "application" / "agent" / "dependencies.py",
            source_root / "necli" / "application" / "frontend" / "dependencies.py",
        ]
    )

    for path in paths:
        allowed = set(sys.stdlib_module_names) | {"necli", "__future__"}

        if "application" in path.parts:
            allowed.update({"application", "agent"})

        tree = ast.parse(source=path.read_text(encoding="utf-8"))

        for node in ast.walk(node=tree):
            if isinstance(node, ast.Import):
                assert all(alias.name.split(".")[0] in allowed for alias in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, path
                assert node.module.split(".")[0] in allowed, (path, node.module)
