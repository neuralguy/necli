import asyncio
import os
from pathlib import Path

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.headless_services import CallbackDelivery, unrecorded_continuation
from necli.application.agent.lifecycle_operations import prepare_interactive_system_prompt
from necli.application.agent.main_lifecycle import MainLifecycle
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import UserRequest
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.resources.prompts.base import SUBAGENTS_SWARM
from tests.agent.explicit_services import make_conversation, make_run


def test_main_lifecycle_prepare_omits_session_identity(tmp_path: Path) -> None:
    """Keep session identity out of the headless preparation path"""
    ctx = AgentContext(working_dir=str(tmp_path), mode="swarm")
    conversation = make_conversation(provider_id="prov", model_id="mod")
    run = make_run(context=ctx, conversation=conversation)
    lifecycle = MainLifecycle(
        context=ctx,
        conversation=conversation,
        model="Display Name",
        session=None,
        delivery=CallbackDelivery(),
        continuation=unrecorded_continuation,
        prompt_hooks=lambda **kwargs: "",
        execute_batch=None,
        hooks=run.hooks,
        background=run.runtime.background,
    )
    request = AgentRunRequest(
        request=UserRequest(text="hello"), is_continuation=True, background_resume=True
    )
    prepared = asyncio.run(lifecycle.prepare(request=request))
    system_prompt = prepared.profile.model.canonical_request.system_prompt

    assert "- Model:" not in system_prompt
    assert "provider:" not in system_prompt
    assert "- Mode: swarm" in system_prompt
    assert SUBAGENTS_SWARM in system_prompt
    assert "Display Name" not in system_prompt


@pytest.mark.parametrize("automatic", ["background", "mentor"])
def test_interrupted_tasks_prefix_next_user_message(tmp_path: Path, automatic: str) -> None:
    """Deliver real process cancellation only with the next user request"""
    ctx = AgentContext(working_dir=str(tmp_path))
    conversation = make_conversation()
    run = make_run(context=ctx, conversation=conversation)
    background = run.runtime.background
    lifecycle = MainLifecycle(
        context=ctx,
        conversation=conversation,
        model="test-model",
        session=None,
        delivery=CallbackDelivery(),
        continuation=unrecorded_continuation,
        prompt_hooks=lambda **kwargs: "",
        execute_batch=None,
        hooks=run.hooks,
        background=background,
    )
    job_id = background.start_background(command="sleep 30", cwd=str(tmp_path), env=dict(os.environ))

    try:
        assert background.cancel_background(job_id=job_id)
        assert not background.cancel_background(job_id=job_id)
        prepared = asyncio.run(main=lifecycle.prepare(request=AgentRunRequest(
            request=UserRequest(text="automatic"),
            is_continuation=True,
            background_resume=automatic == "background",
            user_initiated=False,
        )))
        assert prepared.profile.model.canonical_request.messages[-1].content == "automatic"
        prepared = asyncio.run(main=lifecycle.prepare(request=AgentRunRequest(
            request=UserRequest(text="continue"), is_continuation=True,
        )))
        assert prepared.profile.model.canonical_request.messages[-1].content == (
            f"[Background task interrupted by user: {job_id}]\nCommand: sleep 30\n\ncontinue"
        )
        prepared = asyncio.run(main=lifecycle.prepare(request=AgentRunRequest(
            request=UserRequest(text="again"), is_continuation=True,
        )))
        assert prepared.profile.model.canonical_request.messages[-1].content == "again"
    finally:
        background.close()


def test_headless_delivery_omits_session_identity(tmp_path: Path) -> None:
    """Keep session identity out of canonical headless delivery"""
    context = AgentContext(working_dir=str(tmp_path), mode="agent")
    conversation = make_conversation(provider_id="prov", model_id="mod")
    make_run(context=context, conversation=conversation)
    adapter = asyncio.run(
        CallbackDelivery().create(
            canonical_request=ModelRequest(
                messages=(ModelMessage(role="user", content="hello"),), system_prompt=""
            ),
            request=AgentRunRequest(request=UserRequest(text="hello")),
            context=context,
            conversation=conversation,
            model="Display Name",
            session=None,
        )
    )

    assert "- Model:" not in adapter.canonical_request.system_prompt
    assert "provider:" not in adapter.canonical_request.system_prompt
    assert "Display Name" not in adapter.canonical_request.system_prompt


def test_interactive_prompt_never_uses_display_name(tmp_path: Path) -> None:
    """Keep model, provider, and display name out of the interactive prompt"""
    ctx = AgentContext(working_dir=str(tmp_path), mode="agent")
    conversation = make_conversation(provider_id="prov", model_id="mod")
    make_run(context=ctx, conversation=conversation)
    prompt = asyncio.run(prepare_interactive_system_prompt(ctx=ctx))

    assert "- Model:" not in prompt
    assert "provider:" not in prompt
    assert "Display Name" not in prompt


