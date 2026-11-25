import asyncio
from pathlib import Path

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
    ctx.conversation = conversation
    make_run(context=ctx, conversation=conversation)
    prompt = asyncio.run(prepare_interactive_system_prompt(ctx=ctx))

    assert "- Model:" not in prompt
    assert "provider:" not in prompt
    assert "Display Name" not in prompt


