from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from necli.application.agent.subagents.control import SubagentControl
from necli.application.agent.subagents.scheduler import subagent_budgets
from necli.bootstrap.subagents import make_subagent_worker_resources
from necli.core.models.agent import ModelSelection
from necli.core.ports.events import NullEventSink
from necli.infrastructure.subagents.progress import ProgressStoreFactory
from necli.infrastructure.tools.shell import SUBAGENT_FOREGROUND_TIMEOUT_SECONDS
from necli.interfaces.cli.commands.mentor import MentorSession, _MentorRunner
from necli.resources.prompts.mentor import MENTOR_SYSTEM_PROMPT
from necli.resources.prompts.subagents import build_subagent_system_extension


def make_mentor_session_factory(
    *,
    registry,
    settings,
    hooks,
    diagnostics,
    cancellation_factory,
    memory_repository,
    background_process_control,
    model_gateway,
    prompt_assembler_factory,
    prompt_builder,
    scratch_root: Path,
):
    """Return a factory scoped to one running agent context and its permission policy."""
    store_factory = ProgressStoreFactory(root=scratch_root)

    def create(*, mentor, working_dir, compress_history, context):
        if Path(working_dir).resolve() != Path(context.working_dir).resolve():
            raise ValueError("Mentor working directory differs from the active agent context")
        catalog, model_access, executor_factory = make_subagent_worker_resources(
            context=context,
            registry=registry,
            settings=settings,
            hooks=hooks,
            diagnostics=diagnostics,
            memory_repository=memory_repository,
            background_process_control=background_process_control,
            model_gateway=model_gateway,
            worker_event_sink=NullEventSink(),
        )
        run_id = f"mentor-{uuid4().hex}"
        store = store_factory(run_id=run_id)
        store.initialize(total=1)
        max_context_tokens, max_wall_sec = subagent_budgets(task_count=1)

        def create_runner(*, mentor, working_dir, control, event_sink):
            return _MentorRunner(
                index=0,
                prompt="",
                provider_id=mentor.provider_id,
                model_id=mentor.model_id,
                proof=(
                    f"Working directory: {Path(working_dir).resolve()}\n"
                    f"Today's date: {datetime.now().strftime('%a %b %d %H:%M:%S %Y')}"
                ),
                event_sink=event_sink,
                run_id=run_id,
                control=control,
                lease=None,
                role="mentor",
                project_root=working_dir,
                model_access=model_access,
                prompt_assembler=prompt_assembler_factory(
                    model=ModelSelection(
                        provider_id=mentor.provider_id,
                        model_id=mentor.model_id,
                    )
                ),
                prompt_builder=prompt_builder,
                build_system_extension=build_subagent_system_extension,
                catalog=catalog,
                executor=executor_factory(control=control, role="mentor"),
                store=store,
                foreground_timeout_seconds=SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
                diagnostics=diagnostics,
                max_context_tokens=max_context_tokens,
                max_wall_sec=max_wall_sec,
                system_prompt=MENTOR_SYSTEM_PROMPT,
            )

        return MentorSession(
            mentor=mentor,
            working_dir=working_dir,
            compress_history=compress_history,
            runner_factory=create_runner,
            executor_factory=executor_factory,
            control_factory=lambda: SubagentControl(cancellation_factory=cancellation_factory),
            instructions_get=lambda: str(settings.get(key="mentor_instructions", default="")),
        )

    return create
