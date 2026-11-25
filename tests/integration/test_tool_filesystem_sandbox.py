import shlex
import subprocess
import sys
from dataclasses import replace
from shutil import which
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.diagnostics import NullDiagnosticSink
from necli.application.permissions.policy import AllowAllPermissionPolicy
from necli.bootstrap.run_tools import _handler_directory
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime import sandbox
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.shell import ShellTool


@pytest.fixture
def runtime(tmp_path):
    """Bind real tool handlers, sandbox policy, and managed shell processes"""
    workspace = tmp_path / "project"
    workspace.mkdir()
    outside = tmp_path / "project-other"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("external secret\n", encoding="utf-8")
    inside = workspace / "inside.txt"
    inside.write_text("ordinary text\n", encoding="utf-8")
    settings = {"sandbox": {"mode": "workspace"}}
    source = SimpleNamespace(get=lambda *, key, default=None: settings.get(key, default))
    registry = create_builtin_tool_registry()
    sink = NullEventSink()
    supervisor = BackgroundSupervisor(event_sink=sink)
    shell = ShellTool(background=supervisor)
    scope = CancellationScope(processes=supervisor)
    registry.register(tool=replace(registry.get(name="shell"), handler=lambda *, call: shell.execute(
        call=call, working_directory=workspace, cancel_source=scope,
    )))
    hooks = Mock(run=Mock(return_value={}))
    catalog = RegistryToolCatalog(registry=registry, settings=source)
    executor = RegistryToolExecutor(
        registry=registry, catalog=catalog, permission_policy=AllowAllPermissionPolicy(),
        event_sink=sink, hooks=hooks, diagnostics=NullDiagnosticSink(),
        cancellation_factory=lambda: scope, mode=AgentMode.AGENT, handler_context=_handler_directory,
        bind_cancellation=lambda *, cancellation: None, sandbox_workspace=workspace,
    )

    async def execute(*, tool, directory=workspace, **arguments):
        """Execute a real call in the selected tool directory"""
        call = ToolCall(tool_name=tool, command=arguments.get("command", tool), args=arguments)
        return await executor.execute(call=call, working_directory=directory)

    try:
        yield SimpleNamespace(execute=execute, settings=settings, workspace=workspace, outside=outside,
                              secret=secret, inside=inside, catalog=catalog, hooks=hooks, supervisor=supervisor)
    finally:
        supervisor.close()


async def test_native_tools_reject_traversal_and_filter_symlinks(runtime):
    """Follow allowed paths without exposing files reached through external links"""
    external_link = runtime.workspace / "linked.txt"
    external_link.symlink_to(runtime.secret)
    (runtime.workspace / "linked-dir").symlink_to(runtime.outside, target_is_directory=True)
    (runtime.workspace / "local.txt").symlink_to(runtime.inside)
    result = await runtime.execute(tool="read", path="local.txt")
    assert result.status == "ok"
    assert "ordinary text" in result.output

    for path in ("../project-other/secret.txt", "linked.txt", "linked-dir/secret.txt", str(runtime.secret)):
        result = await runtime.execute(tool="read", path=path)
        assert result.status == "error"
        assert result.output.startswith("[sandbox] Access outside allowed folders:")

    result = await runtime.execute(tool="grep", path=".", pattern="external secret")
    assert result.output == "No matches found"
    result = await runtime.execute(tool="create_file", path="linked.txt", content="changed")
    assert result.status == "error"
    assert runtime.secret.read_text(encoding="utf-8") == "external secret\n"
    assert runtime.hooks.run.call_count == 0


async def test_custom_scope_and_workspace_inheritance(runtime):
    """Do not grant a subagent's execution directory or imply the current workspace in custom mode"""
    result = await runtime.execute(tool="read", directory=runtime.outside, path="secret.txt")
    assert result.status == "error"
    runtime.settings["sandbox"] = {"mode": "custom", "directories": [str(runtime.outside)]}
    result = await runtime.execute(tool="read", path=str(runtime.secret))
    assert result.status == "ok"
    assert "external secret" in result.output
    result = await runtime.execute(tool="read", path="inside.txt")
    assert result.status == "error"
    assert not {"workflow", "search_sessions", "skill", "web_fetch"} & {
        item.name for item in runtime.catalog.descriptors(mode=AgentMode.SWARM)
    }
    result = await runtime.execute(tool="search_sessions", query="secret")
    assert result.output == "[sandbox] Tool 'search_sessions' requires access to all folders"


async def test_docx_checks_rewritten_names_and_embedded_paths(runtime):
    """Reject out-of-scope inputs even when nested or inferred from a filename"""
    external_doc = runtime.outside / "existing.docx"
    external_doc.write_bytes(b"external document")
    (runtime.workspace / "report.docx").symlink_to(external_doc)
    result = await runtime.execute(tool="docx", action="create", path="report.unknown")
    assert result.status == "error"
    assert result.output.startswith("[sandbox] Access outside allowed folders:")
    assert external_doc.read_bytes() == b"external document"
    result = await runtime.execute(tool="docx", action="create", path="new.docx",
                                   blocks=[{"type": "image", "path": str(runtime.secret)}])
    assert result.status == "error"
    assert "[sandbox] Access outside allowed folders:" in result.output
    assert not (runtime.workspace / "new.docx").exists()


async def test_shell_fails_closed_without_bubblewrap(runtime, monkeypatch):
    """Never invoke user-selected shell commands without the isolation executable"""
    monkeypatch.setattr(sandbox, "which", lambda **_: None)
    result = await runtime.execute(tool="shell", command="touch marker.txt")
    assert result.status == "error"
    assert result.output == "[sandbox] Restricted shell requires Linux with Bubblewrap (bwrap)"
    assert not (runtime.workspace / "marker.txt").exists()


async def test_background_shell_cannot_write_beyond_allowed_roots(runtime):
    """Verify both allowed writes and outside denial through the real background supervisor"""
    bwrap = which(cmd="bwrap", path="/usr/bin:/bin")

    if sys.platform != "linux" or bwrap is None:
        pytest.skip("Bubblewrap is not installed on Linux")

    probe = subprocess.run(args=[bwrap, "--unshare-user", "--unshare-all", "--ro-bind", "/", "/", "/bin/true"],
                           capture_output=True, timeout=5)

    if probe.returncode != 0:
        pytest.skip(probe.stderr.decode(errors="replace"))

    outside = runtime.outside / "blocked.txt"
    result = await runtime.execute(tool="shell", background=True,
                                   command=f"touch allowed.txt && if touch {shlex.quote(str(outside))}; then exit 1; fi")
    assert result.status == "ok"
    finished = runtime.supervisor.wait_background_result(job_id=result.data["background_task_id"])
    assert finished.status == "ok"
    assert (runtime.workspace / "allowed.txt").is_file()
    assert not outside.exists()
