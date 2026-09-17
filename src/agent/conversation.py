"""Defines run-scoped provider conversations and their creation gateway

Classes:
    ModelConversation - Owns one run's native provider session and its activation context
        selection - Builds the run model selection from the native session
        activate - Binds the native session while the context is active
        reset - Clears the native provider message history
        close_pending_calls - Closes unmatched native calls before a conversation ends
        close - Closes unmatched native calls before completing the lifecycle
    ProviderModelGateway - Creates independent provider conversations for agent runs
        open_conversation - Creates a conversation for a selected provider model
        close - Completes the asynchronous gateway lifecycle
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

from agent.models import ModelSelection
from apis.agent_adapter import (
    ApiSession,
    bind_api_session,
    close_pending_native_tool_calls,
    reset_api_session,
)


@dataclass(slots=True)
class ModelConversation:
    """Owns provider-native history for one logical agent run"""

    session: ApiSession

    @property
    def selection(self) -> ModelSelection:
        """Build the model selection represented by the native session"""
        return ModelSelection(
            provider_id=self.session.provider_id,
            model_id=self.session.model_id,
            display_name=self.session.model_id,
        )

    @contextmanager
    def activate(self) -> Generator[ModelConversation, None, None]:
        """Bind this conversation's native session for the current context"""
        token = bind_api_session(session=self.session)

        try:
            yield self
        finally:
            reset_api_session(token=token)

    def reset(self) -> None:
        """Clear the native provider message history"""
        self.session.messages.clear()

    def close_pending_calls(self, reason: str) -> int:
        """Close unmatched native calls with a skipped result"""
        with self.activate():
            return close_pending_native_tool_calls(reason=reason)

    async def close(self) -> None:
        """Close unmatched native calls before completing the lifecycle"""
        self.close_pending_calls(reason="conversation closed")


class ProviderModelGateway:
    """Creates independent provider conversations without global ownership"""

    def open_conversation(self, selection: ModelSelection) -> ModelConversation:
        """Create a conversation for the selected provider model"""
        return ModelConversation(
            session=ApiSession(
                provider_id=selection.provider_id,
                model_id=selection.model_id,
            )
        )

    async def close(self) -> None:
        """Complete the asynchronous gateway lifecycle"""
        return None
