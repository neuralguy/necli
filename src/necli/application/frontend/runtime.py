from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from necli.application.agent.lifecycle_operations import stop_background_subagent_tasks
from necli.application.agent.working import finish_working_round
from necli.application.history_mapper import restore_api_session_history

if TYPE_CHECKING:
    from necli.application.frontend.contracts import (
        FrontendAgentRun,
        ModeChangedCallback,
        ModelChangedCallback,
    )

from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.core.ports.model import ModelConversation


class FrontendRuntimeService:
    """Coordinate neutral runtime actions for one agent run"""

    def __init__(self, *, agent_run: FrontendAgentRun, on_model_changed: ModelChangedCallback | None = None, on_mode_changed: ModeChangedCallback | None = None, invalidate_model_callback: Callable[[], None] | None = None):
        """Store a run and optional change callbacks"""
        self._agent_run = agent_run
        self._on_model_changed = on_model_changed
        self._on_mode_changed = on_mode_changed
        self._invalidate_model_callback = invalidate_model_callback

    @property
    def agent_run(self):
        """Return the owned run"""
        return self._agent_run

    @property
    def session(self):
        """Return the run's current session"""
        return self._agent_run.session

    @property
    def model_label(self):
        """Return the selected model display label"""
        return self._agent_run.model.display_name or self._agent_run.model.model_id

    @property
    def working_directory(self):
        """Return the run working directory"""
        return self._agent_run.working_directory

    @property
    def mode(self):
        """Return the active mode value"""
        return self._agent_run.mode.value

    @property
    def turn_active(self) -> bool:
        """Report whether the conversation is currently reserved for a turn or model change"""
        return self._agent_run.turn_lock.locked()

    async def activate_model(self, *, provider_id: str, model_id: str, display_name: str = ""):
        """Activate a new model conversation after the active turn releases it"""
        selection = ModelSelection(provider_id=provider_id, model_id=model_id, display_name=display_name)

        async with self._agent_run.turn_lock:
            previous = self._agent_run.conversation
            conversation = self._agent_run.runtime.model_gateway.open(selection=selection)
            await previous.close()
            self._agent_run.replace_conversation(conversation=conversation)

            if self._agent_run.session is not None:
                restore_api_session_history(session=self._agent_run.session, api_session=conversation.session)

            if self._on_model_changed is not None:
                self._on_model_changed(model_label=self.model_label)

            return conversation

    async def refresh_active_model(self) -> ModelConversation:
        """Refresh the selected conversation after the active turn releases it"""
        async with self._agent_run.turn_lock:
            previous = self._agent_run.conversation
            selection = self._agent_run.model
            api_session = previous.session
            self.invalidate_model()
            await previous.close()
            conversation = self._agent_run.runtime.model_gateway.open(selection=selection)
            conversation.session.messages = list(api_session.messages)
            conversation.session.request_count = api_session.request_count
            conversation.session.image_description_cache = dict(api_session.image_description_cache)
            self._agent_run.replace_conversation(conversation=conversation)
            self._agent_run.model = selection
            return conversation

    def invalidate_model(self) -> None:
        """Invalidate cached provider instances through the injected callback"""

        if self._invalidate_model_callback is not None:
            self._invalidate_model_callback()

    def set_mode(self, *, mode: str) -> None:
        """Update the active mode"""
        self._agent_run.mode = AgentMode(value=mode)
        self._agent_run.context.mode = mode

        if self._on_mode_changed is not None:
            self._on_mode_changed(mode=mode)

    def soft_stop(self) -> bool:
        """Request graceful interruption of the active run"""
        if self._agent_run.context.interrupted:
            return False

        self._agent_run.context.interrupted = True
        return True

    def hard_stop(self) -> None:
        """Request immediate interruption of the active run"""
        context = self._agent_run.context
        context.interrupted = True
        context.hard_interrupted = True
        context.interrupt_level = 2

        if context.tool_cancel_scope is not None:
            context.tool_cancel_scope.cancel()

    async def stop_background_wait(self) -> None:
        """Cancel delegated tasks and end the round without triggering automatic resumption"""
        context = self._agent_run.context
        await stop_background_subagent_tasks(ctx=context)
        finish_working_round(ctx=context, force=True, outcome="stopped")
