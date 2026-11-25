import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

from necli.application.agent.subagent_api import _ApiSubagentRunner, run_api_subagents
from necli.application.agent.subagents.control import SubagentControl
from necli.application.model_routes import ModelRouteResolver
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.core.models.mode import AgentMode
from necli.core.models.prompts import PromptTemplates
from necli.core.models.provider_messages import AIMessage
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy
from necli.infrastructure.tools.files.read import read
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.shell import execute_shell


class Catalog:
    """Supply explicitly owned tool descriptors for auxiliary tests"""

    def __init__(self):
        """Create the role-aware shell descriptor"""
        self.shell = ToolDescriptor(
            name="shell",
            description="Run a shell command",
            category="process",
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "background": {"type": "boolean", "default": False},
                },
                "required": ["command"],
            },
            policy=ToolPolicy(
                allowed_modes=frozenset({AgentMode.AGENT, AgentMode.PLANNING}),
                scheduling="serial",
                stream_phase="inline",
                background_capable=True,
                allowed_roles=frozenset({"scout", "implementer", "verifier", "mentor"}),
            ),
        )

    def descriptors(self, *, mode):
        """Return descriptors enabled for the requested mode"""
        if mode in self.shell.policy.allowed_modes:
            return [self.shell]

        return []

    def get(self, *, name):
        """Return the named test descriptor"""
        if name == self.shell.name:
            return self.shell

        return None

    def all_descriptors(self):
        """Return every test descriptor"""
        return [self.shell]


class Executor:
    """Execute shell calls without ambient registry or workspace binding"""

    async def execute(self, *, call, working_directory):
        """Run real source reads or foreground shell calls with explicit dependencies"""
        if call.tool_name == "read":
            return read(call=ToolCall(
                command=call.command, tool_name="read",
                args={**call.args, "path": str(working_directory / call.args["path"])},
            ))

        return await asyncio.to_thread(
            execute_shell,
            call=call,
            working_directory=working_directory,
            background=Mock(),
            cancel_source=None,
            foreground_timeout_seconds=300.0,
        )


def collaborators():
    """Build explicit neutral services and a test-owned shell executor"""
    providers = SimpleNamespace(
        get_provider=lambda *, provider_id: None, resolve_model=lambda *, query: None
    )
    settings = SimpleNamespace(get=lambda *, key, default=None: default)

    def create_prompt_context_assembler():
        """Construct a real assembler with deterministic acquisition dependencies"""
        return PromptContextAssembler(
            working_directory=lambda path: path,
            git_branch=lambda path: "",
            platform_text=lambda: "test platform",
            project_instructions=lambda path: "",
            user_role=lambda: None,
            skills=lambda: [],
            mcp_tools=lambda: [],
            clock=lambda: datetime(year=2026, month=10, day=7),
        )

    return dict(
        foreground_timeout_seconds=300.0,
        diagnostics=MagicMock(),
        model_access=Mock(request=AsyncMock(return_value=AIMessage(content="done"))),
        routes=ModelRouteResolver(settings=settings, providers=providers),
        providers=providers,
        prompt_assembler_factory=create_prompt_context_assembler,
        prompt_builder=PromptBuilder(
            templates=PromptTemplates(
                role="Test role",
                role_enforcement="Test enforcement",
                base="{externals}",
                mode_planning="Planning",
                subagents_swarm="Swarm",
                subagents_agent="Test guide",
            )
        ),
        build_system_extension=lambda **kwargs: (),
        catalog=Catalog(),
        executor_factory=lambda **kwargs: Executor(),
    )


def control():
    """Create one control with explicitly supplied process cancellation"""
    return SubagentControl(cancellation_factory=lambda: CancellationScope(processes=Mock()))


def runner(**kwargs):
    """Construct a worker with explicit runtime collaborators"""
    services = collaborators()
    kwargs.setdefault("project_root", str(Path.cwd()))
    kwargs.setdefault("foreground_timeout_seconds", services["foreground_timeout_seconds"])
    kwargs.setdefault("diagnostics", services["diagnostics"])
    kwargs.setdefault("model_access", services["model_access"])
    kwargs.setdefault(
        "prompt_assembler",
        services["prompt_assembler_factory"](),
    )
    kwargs.setdefault("prompt_builder", services["prompt_builder"])
    kwargs.setdefault("build_system_extension", services["build_system_extension"])
    kwargs.setdefault("catalog", services["catalog"])
    kwargs.setdefault("executor", services["executor_factory"]())
    kwargs.setdefault(
        "store", Mock(progress_path=Path("progress.md"), shared_path=Path("shared.md"))
    )
    return _ApiSubagentRunner(**kwargs)


def run_tasks(**kwargs):
    """Call task execution with explicit services and the scripted store"""
    kwargs.pop("run_dir")
    kwargs["store"] = kwargs.pop("progress_repository")
    return run_api_subagents(**kwargs, **collaborators())

