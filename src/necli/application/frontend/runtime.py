from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from necli.application.history_mapper import restore_api_session_history

if TYPE_CHECKING:
    from necli.application.frontend.contracts import FrontendAgentRun, ModelChangedCallback, ModeChangedCallback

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

    async def activate_model(self, *, provider_id: str, model_id: str, display_name: str = ""):
        """Open and activate a model conversation while preserving run context"""
        selection = ModelSelection(provider_id=provider_id, model_id=model_id, display_name=display_name)
        previous = self._agent_run.conversation
        await previous.close()
        conversation = self._agent_run.runtime.model_gateway.open(selection=selection)
        self._agent_run.replace_conversation(conversation=conversation)

        if self._agent_run.session is not None:
            restore_api_session_history(session=self._agent_run.session, api_session=conversation.session)

        if self._invalidate_model_callback is not None:
            self._invalidate_model_callback()

        if self._on_model_changed is not None:
            self._on_model_changed(model_label=self.model_label)

        return conversation

    async def refresh_active_model(self) -> ModelConversation:
        """Reopen the selected conversation while preserving explicit API state"""
        previous = self._agent_run.conversation
        selection = self._agent_run.model
        api_session = previous.session
        self.invalidate_model()
        await previous.close()
        conversation = self._agent_run.runtime.model_gateway.open(selection=selection)
        conversation.session.messages = list(api_session.messages)
        conversation.session.request_count = api_session.request_count
        conversation.session.image_fallback = api_session.image_fallback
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
        previous_mode = self._agent_run.mode
        self._agent_run.mode = AgentMode(value=mode)
        self._agent_run.context.mode = mode

        if previous_mode != self._agent_run.mode:
            notice = self._agent_run.context.prompt_builder.mode_switch_notice(mode=self._agent_run.mode)
            self._agent_run.context.api_session.add_user(content=notice, synthetic=True)

            if self._agent_run.session is not None:
                self._agent_run.session.add_system_message(content=notice)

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
        self._agent_run.context.interrupted = True
        self._agent_run.context.hard_interrupted = True
