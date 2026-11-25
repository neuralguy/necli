from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Awaitable, Callable
import asyncio
import time

from necli.core.models.agent_events import SubagentProgressEvent
from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.control import SubagentControl
from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.provider_messages import HumanMessage, SystemMessage
from necli.core.models.providers import ModelConfigurationView
from necli.interfaces.cli.ui.provider_usage import format_provider_usage
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.resources.prompts.mentor import (
    MENTOR_SYSTEM_PROMPT,
    build_mentor_evaluation_prompt,
    build_mentor_recheck_prompt,
)
from necli.interfaces.cli.ui.agent.subagent_view import SubagentBuffer
from necli.interfaces.cli.ui.menu import select_api_model_menu
from necli.interfaces.cli.ui.overlays import settings_menu


@dataclass(frozen=True, slots=True)
class Mentor:
    """Store the active mentor model selection"""

    provider_id: str
    model_id: str
    model_label: str


@dataclass(frozen=True, slots=True)
class MentorEvaluation:
    """Store one mentor verdict and report"""

    verdict: str
    report: str


class MentorEventSink:
    """Forward factual mentor progress events to the active view buffer"""

    def __init__(self, *, buffer: SubagentBuffer | None) -> None:
        """Bind progress delivery to the current review buffer"""
        self.buffer = buffer

    def emit(self, *, event: SubagentProgressEvent) -> None:
        """Forward one runtime progress event to the view buffer"""
        if self.buffer is None:
            return

        if event.kind == "queued":
            self.buffer.on_queued()
        elif event.kind == "started":
            self.buffer.on_start()
        elif event.kind == "chunk":
            self.buffer.on_chunk(text=event.text)
        elif event.kind == "iteration":
            self.buffer.on_iteration(n=event.iteration)
        elif event.kind == "usage":
            self.buffer.on_usage(usage_metadata=event.usage)
        elif event.kind == "tool_started":
            self.buffer.on_tool_start(
                tool_name=event.call.tool_name,
                command=event.call.command,
                args=event.call.args,
            )
        elif event.kind == "tool_finished":
            self.buffer.on_tool_done(
                elapsed=event.elapsed,
                error=event.result.status == "error",
                output=event.result.output,
            )
        elif event.kind == "done":
            self.buffer.on_done(response=event.text)
        elif event.kind == "error":
            self.buffer.on_error(error=event.text)


class _MentorRunner(_ApiSubagentRunner):
    """Run mentor reviews inside one persistent subagent session"""

    def __init__(self, *args, system_prompt: str, **kwargs) -> None:
        """Store a fixed system prompt used by every mentor review"""
        super().__init__(*args, **kwargs)
        self._mentor_system_prompt = system_prompt
        self._session_started = False

    def _build_system_prompt(self) -> str:
        """Return the fixed mentor system prompt instead of the agent prompt"""
        return self._mentor_system_prompt

    async def review(self, prompt: str) -> tuple[str, int, str | None]:
        """Append one review request to the conversation and run model and tools"""
        if not self._session_started:
            self.messages.append(SystemMessage(content=self._build_system_prompt()))
            self._session_started = True

        self.messages.append(HumanMessage(content=prompt))
        # A persistent conversation still needs a new wall-clock budget for
        # each review, otherwise its first creation time expires future runs.
        self.activity_start_time = time.monotonic()
        self._last_input_tokens = 0
        return await self._run_kernel(enforce_role_contract=False)


class MentorSession:
    """Keep one persistent mentor conversation between task reviews"""

    def __init__(
        self, *, mentor: Mentor, working_dir: str,
        compress_history: Callable[..., Awaitable[tuple[str, str]]],
        runner_factory: Callable[..., _MentorRunner],
        control_factory: Callable[[], SubagentControl],
        instructions_get: Callable[[], str],
        executor_factory: Callable[..., object],
    ) -> None:
        """Keep review state; all executable dependencies come from necli.bootstrap."""
        self.mentor = mentor
        self.working_dir = working_dir
        self._compress_history = compress_history
        self._runner_factory = runner_factory
        self._control_factory = control_factory
        self._instructions_get = instructions_get
        self._executor_factory = executor_factory
        self._runner: _MentorRunner | None = None
        self._review_count = 0
        self._event_sink = MentorEventSink(buffer=None)
        self._control = control_factory()

    async def review(
        self,
        *,
        task: str,
        assistant_result: str,
        changed_files: str,
        buffer: SubagentBuffer | None = None,
    ) -> MentorEvaluation:
        """Run one mentor review, reusing the persistent conversation"""
        self._review_count += 1
        self._event_sink.buffer = buffer

        self._control = buffer.control if buffer is not None else self._control_factory()
        if self._control is None:
            raise RuntimeError("Mentor view is missing an injected cancellation control")
        if self._control.cancel_requested:
            raise RuntimeError("Mentor review cannot reuse a cancelled control")

        prompt: str

        if self._runner is None:
            self._runner = self._build_runner(buffer=buffer)
            prompt = build_mentor_evaluation_prompt(
                task=task,
                assistant_result=assistant_result,
                changed_files=changed_files,
                instructions=self._instructions_get(),
            )
        else:
            if self._review_count > 1:
                await self._compress()
            prompt = build_mentor_recheck_prompt(
                task=task,
                assistant_result=assistant_result,
                changed_files=changed_files,
            )
            self._runner.event_sink = self._event_sink
            self._runner.control = self._control
            self._runner.executor = self._executor_factory(control=self._control, role="verify")

        # Retain this review's control. A menu action may reset the mentor
        # session while the model is still unwinding after cancellation.
        review_control = self._control
        review_control.bind_task(task=asyncio.current_task())
        try:
            text, _iterations, error = await self._runner.review(prompt)
        finally:
            review_control.bind_task(task=None)

        if error is not None:
            raise RuntimeError(error)

        return _parse_verdict(report=text.strip())

    def cancel_active_review(self) -> None:
        """Stop an in-flight review without cancelling an unrelated agent task."""
        if self._runner is not None:
            self._control.request_cancel()

    def reset(self) -> None:
        """Drop the persistent conversation so the next review starts fresh"""
        self._runner = None
        self._review_count = 0
        self._event_sink = MentorEventSink(buffer=None)
        self._control = self._control_factory()

    async def _compress(self) -> None:
        """Replace the mentor conversation with a model-generated summary"""
        if self._runner is None:
            return

        history_lines: list[str] = []

        for message in self._runner.messages:
            role = getattr(message, "type", None) or message.__class__.__name__
            content = getattr(message, "content", "")
            history_lines.append(f"{role}: {content}")

        history_text = "\n\n".join(history_lines)

        if not history_text.strip():
            return

        compressed, _model = await self._compress_history(
            history_text=history_text, action="compress",
        )
        compressed = compressed.strip()

        if not compressed:
            return

        self._runner.messages = [
            SystemMessage(
                content=f"{self._runner._build_system_prompt()}\n\n[Compressed mentor context]\n{compressed}",
            )
        ]

    def _build_runner(self, *, buffer: SubagentBuffer | None) -> _MentorRunner:
        """Create the subagent runner that executes the mentor conversation"""
        return self._runner_factory(
            mentor=self.mentor, working_dir=self.working_dir,
            control=self._control, event_sink=self._event_sink,
        )


def _parse_verdict(report: str) -> MentorEvaluation:
    """Parse the strict first-line verdict from a mentor report"""
    if report:
        first_line = report.splitlines()[0].strip().upper()
    else:
        first_line = ""

    if first_line == "VERDICT: PASS":
        return MentorEvaluation(verdict="PASS", report=report)

    return MentorEvaluation(
        verdict="FAIL",
        report=f"VERDICT: FAIL\n\n{tr(key='mentor.invalid_verdict')}\n\n{report}".rstrip(),
    )


def _available_models(*, services: FrontendServices, ui) -> tuple[list[ModelConfigurationView], list[str], list[str]]:
    """Return models from every enabled provider with display metadata"""
    service = services.providers
    active_provider = str(services.settings.get(key="active_api", default=""))
    provider_views = service.list_providers()
    ordered_providers = []

    if active_provider:
        active_view = service.get_provider(provider_id=active_provider)

        if active_view is not None:
            ordered_providers.append(active_view)

    ordered_providers.extend(
        provider
        for provider in provider_views
        if provider.descriptor.id != active_provider and provider.enabled
    )
    models: list[ModelConfigurationView] = []
    providers: list[str] = []
    labels: list[str] = []

    for provider in ordered_providers:
        provider_label = provider.descriptor.name

        if provider.descriptor.capabilities.usage_reporting:
            usage = service.usage(provider_id=provider.descriptor.id)
            provider_label = f"{provider_label}{ui.settings.get(key='symbols.separator')}{format_provider_usage(usage=usage.values)}"

        for model in provider.models:
            models.append(model)
            providers.append(provider.descriptor.id)
            labels.append(provider_label)

    return models, providers, labels


def _resolve_saved_model(*, services: FrontendServices) -> tuple[str, str, str] | None:
    """Resolve the previous mentor model when it remains available"""
    provider_id = str(services.settings.get(key="mentor_provider", default=""))
    model_id = str(services.settings.get(key="mentor_model", default=""))

    if not provider_id or not model_id:
        return None

    provider = services.providers.get_provider(provider_id=provider_id)

    if provider is None or not provider.enabled:
        return None

    model = next(
        (model for model in provider.models if model.model_id == model_id),
        None,
    )

    if model is None:
        return None

    return provider_id, model_id, f"{provider.descriptor.name} / {model.display_name}"


async def mentor_menu(*, enabled: bool, rounds: int, shell, ui) -> int | None:
    """Open the mentor settings panel using the existing shell overlay lifecycle"""
    translate = ui.localization.t

    if enabled:
        value = translate(key="mentor.auto_on")
    else:
        value = translate(key="mentor.auto_off")

    return await settings_menu(
        title=translate(key="mentor.title"),
        subtitle=translate(key="mentor.subtitle"),
        shell=shell,
        items=[
            {"label": translate(key="mentor.auto_review"), "value": value},
            {"label": translate(key="mentor.rounds"), "value": str(rounds)},
            {"label": translate(key="mentor.instructions_edit"), "value": "›"},
            {"label": translate(key="mentor.clear"), "value": "", "role": "error", "divider_before": True},
        ],
        ui=ui,
    )


async def configure_mentor(*, services: FrontendServices, shell, ui) -> Mentor | None:
    """Select the mentor model without changing persistent instructions"""
    saved = _resolve_saved_model(services=services)
    translate = ui.localization.t
    items: list[dict] = []

    if saved is not None:
        items.append(
            {
                "label": saved[2],
                "hint": translate(key="mentor.previous_model_hint"),
                "active": True,
            }
        )

    items.append(
        {
            "label": translate(key="mentor.choose_model"),
            "hint": translate(key="mentor.choose_model_hint"),
            "action": True,
        }
    )
    choice = await card_menu(items=items, title=translate(key="mentor.model_title"), shell=shell, ui=ui)

    if choice is None:
        return None

    if saved is not None and choice == 0:
        provider_id, model_id, model_label = saved
    else:
        models, providers, labels = _available_models(services=services, ui=ui)

        if not models:
            return None

        if saved is not None:
            current_id = saved[1]
        else:
            current_id = ""

        model_choice = await select_api_model_menu(
            api_models=models,
            current_id=current_id,
            group_labels=labels,
            title=translate(key="mentor.model_title"),
            shell=shell,
            ui=ui,
        )

        if model_choice is None:
            return None

        provider_id = providers[model_choice]
        model_id = models[model_choice].model_id
        model_label = f"{services.providers.get_provider(provider_id=provider_id).descriptor.name} / {models[model_choice].display_name}"

    services.settings.set_value(key="mentor_provider", value=provider_id)
    services.settings.set_value(key="mentor_model", value=model_id)
    return Mentor(
        provider_id=provider_id,
        model_id=model_id,
        model_label=model_label,
    )
