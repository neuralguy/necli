from __future__ import annotations

import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

from necli.application.agent.loop_kernel import (
    LoopPolicy,
    ModelToolLoop,
    RunBudget,
    RunProfile,
    ToolCatalogView,
)
from necli.application.agent.sanitizer import sanitize_response
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.tools.tool_calls import build_repeat_tool_notice, native_tool_calls_to_calls
from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.provider_messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.tools import ToolCatalog, ToolExecutor

_MAX_COMMIT_AGENT_ITERATIONS = 40
_ALLOWED_GIT_SUBCOMMANDS = {"add", "commit", "diff", "log", "rev-parse", "status"}


def _is_allowed_git_command(command: str) -> bool:
    """Validate one uncomposed Git command against the commit agent policy"""
    try:
        lexer = shlex.shlex(instream=command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False

    if len(tokens) < 2 or tokens[0] != "git" or tokens[1] not in _ALLOWED_GIT_SUBCOMMANDS:
        return False

    if any(token in {";", "&", "&&", "|", "||", "<", ">", "<<", ">>"} for token in tokens):
        return False

    if tokens[1] == "commit" and "--amend" in tokens[2:]:
        return False

    return "$(" not in command and "`" not in command and "\n" not in command


async def _call_model(
    messages: list[BaseMessage],
    provider_id: str,
    model_id: str,
    schemas: list[dict[str, Any]],
    model_access: ModelAccess,
) -> tuple[str, list[dict[str, Any]]]:
    """Send the session history to the configured model with shell schemas"""
    response = await model_access.request(
        selection=ModelSelection(provider_id=provider_id, model_id=model_id),
        messages=messages,
        tools=schemas,
    )
    return response.content, response.tool_calls


async def _execute(
    *, calls: list[ToolCall], working_dir: str, executor: ToolExecutor
) -> list[ToolResult]:
    """Execute approved Git shell calls in the requested working directory"""
    results: list[ToolResult] = []

    for call in calls:
        # The commit loop only has a foreground Git command capability.  The
        # model can omit optional schema fields, so normalize the foreground
        # default at the execution boundary, not in the model's arguments.
        # Enforce the command allowlist here as well as in the outer tool
        # policy: an injected executor need not know about commit restrictions.
        command = call.args.get("command")
        if (
            not call.is_shell
            or not isinstance(command, str)
            or not _is_allowed_git_command(command=command)
            or call.args.get("background") not in (None, False)
        ):
            results.append(
                ToolResult(
                    name=call.tool_name,
                    status="error",
                    output="Commit agent restricted to one git command per call (foreground only)",
                    exit_code=1,
                    command=call.command,
                )
            )
            continue

        foreground_call = ToolCall(
            id=call.id,
            command=call.command,
            tool_name=call.tool_name,
            args={**call.args, "background": False},
        )
        try:
            results.append(
                await executor.execute(call=foreground_call, working_directory=Path(working_dir))
            )
        except Exception as error:
            results.append(
                ToolResult(
                    name=call.tool_name,
                    status="error",
                    output=f"Tool failed: {type(error).__name__}: {error}",
                    exit_code=1,
                    command=call.command,
                )
            )

    return results


async def _run_commit_agent_impl(
    *,
    provider_id: str,
    model_id: str,
    working_dir: str,
    model_access: ModelAccess,
    prompt_assembler: PromptContextAssembler,
    prompt_builder: PromptBuilder,
    system_extension: Callable[[], str],
    build_task_prompt: Callable[..., str],
    catalog: ToolCatalog,
    executor: ToolExecutor,
    hint: str = "",
    on_status: Callable[[int], None] | None = None,
) -> str:
    """Run the commit agent model and restricted tool loop"""
    context = prompt_assembler.assemble(mode=AgentMode.AGENT, working_dir=working_dir)
    system = prompt_builder.build(context=context) + system_extension()
    schemas = [
        {
            "type": "function",
            "function": {
                "name": descriptor.name,
                "description": descriptor.description,
                "parameters": dict(descriptor.input_schema),
            },
        }
        for descriptor in catalog.descriptors(mode=AgentMode.AGENT)
    ]
    messages: list[BaseMessage] = [
        SystemMessage(content=system),
        HumanMessage(content=build_task_prompt(user_hint=hint)),
    ]

    class CommitLoopAdapter:
        """Adapt model requests, restricted execution, and history formatting"""

        def __init__(self) -> None:
            """Initialize the commit conversation's repeat-call state"""
            self.previous_executed: list[tuple[ToolCall, bool]] = []
            self.repeat_tool_notice = ""

        async def request(self, *, schemas: list[dict], iteration: int) -> AIMessage:
            """Request and sanitize one assistant response"""
            if on_status is not None:
                on_status(iteration)

            raw_text, native_calls = await _call_model(
                messages=messages,
                provider_id=provider_id,
                model_id=model_id,
                schemas=schemas,
                model_access=model_access,
            )
            self.repeat_tool_notice = build_repeat_tool_notice(
                previous_executed=self.previous_executed,
                calls=native_tool_calls_to_calls(native_calls=native_calls),
            )

            return AIMessage(content=sanitize_response(text=raw_text), tool_calls=native_calls)

        async def execute(self, *, calls: list[ToolCall]) -> list[ToolResult]:
            """Execute restricted calls through the injected tool boundary"""
            return await _execute(calls=calls, working_dir=working_dir, executor=executor)

        def append_assistant(self, *, response: AIMessage) -> None:
            """Append the normalized assistant response to commit history"""
            messages.append(response)

        def append_tool_results(
            self, *, native_calls: list[dict], results: list[ToolResult], calls: list[ToolCall]
        ) -> None:
            """Append formatted results and update successful repeat-call state"""
            self.previous_executed = [
                (call, result.status == "ok") for call, result in zip(calls, results, strict=False)
            ]
            results_by_name: dict[str, list[ToolResult]] = {}

            for result in results:
                results_by_name.setdefault(result.name, []).append(result)

            for native_call in native_calls:
                name = native_call.get("name") or ""
                results_for_name = results_by_name.get(name, [])

                if results_for_name:
                    result = results_for_name.pop(0)
                    content = result.output
                    content_length = len(content)

                    if content_length > 20000:
                        marker = f"\n... [{content_length} chars total, truncated] ...\n"
                        available = 20000 - len(marker)
                        head_length = available // 2
                        tail_length = available - head_length
                        content = f"{content[:head_length]}{marker}{content[-tail_length:]}"

                    if result.status == "error":
                        content = f"[error exit={result.exit_code}]\n{content}"
                else:
                    content = f"No result for {name}"

                messages.append(
                    ToolMessage(
                        content=content, tool_call_id=native_call.get("id") or "", name=name
                    )
                )

            if self.repeat_tool_notice:
                messages.append(HumanMessage(content=self.repeat_tool_notice))

    class CommitPolicy(LoopPolicy):
        """Stop on a response without executable calls"""

        def before_request(self, *, iteration: int):
            """Allow every request within the shared loop budget"""
            return None

        def should_continue(self, *, response: AIMessage, calls: list[ToolCall]) -> bool:
            """Continue when the response includes executable calls"""
            return bool(calls)

        def after_tools(
            self, *, response: AIMessage, calls: list[ToolCall], results: list[ToolResult]
        ):
            """Continue after the executed results are appended"""
            return None

    adapter = CommitLoopAdapter()
    outcome = await ModelToolLoop().run(
        profile=RunProfile(
            name="commit",
            model=adapter,
            executor=adapter,
            policy=CommitPolicy(),
            conversation=adapter,
        ),
        catalog=ToolCatalogView(get_schemas=lambda: schemas),
        budget=RunBudget(max_iterations=_MAX_COMMIT_AGENT_ITERATIONS),
    )

    if outcome.stop_reason != "complete":
        raise RuntimeError(f"Commit agent iteration budget exhausted: {outcome.iterations}")

    return sanitize_response(text=outcome.response.content).strip()


async def run_commit_agent(
    *,
    provider_id: str,
    model_id: str,
    working_dir: str,
    model_access: ModelAccess,
    prompt_assembler: PromptContextAssembler,
    prompt_builder: PromptBuilder,
    system_extension: Callable[[], str],
    build_task_prompt: Callable[..., str],
    catalog: ToolCatalog,
    executor: ToolExecutor,
    hint: str = "",
    on_status: Callable[[int], None] | None = None,
) -> str:
    """Run the commit agent with required application collaborators"""
    return await _run_commit_agent_impl(
        provider_id=provider_id,
        model_id=model_id,
        working_dir=working_dir,
        model_access=model_access,
        prompt_assembler=prompt_assembler,
        catalog=catalog,
        executor=executor,
        hint=hint,
        on_status=on_status,
        prompt_builder=prompt_builder,
        system_extension=system_extension,
        build_task_prompt=build_task_prompt,
    )
