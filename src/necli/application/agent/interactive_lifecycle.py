from necli.application.agent import lifecycle_operations
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.conversation import ApiSession


class LiveDelivery:
    """Acquire live streaming without owning prompt or turn lifecycle algorithms"""

    async def create(self, *, canonical_request, request, context, conversation, model, session):
        """Bind stream delivery and telemetry to current run state"""
        adapter = StreamRequestAdapter(
            canonical_request=canonical_request,
            conversation=conversation,
            model=model,
            ctx=context,
            session=session,
            on_prepare_request=lambda: lifecycle_operations.prepare_interactive_system_prompt(ctx=context),
            on_system_prompt_count=lambda api_sys: lifecycle_operations.schedule_system_prompt_count(ctx=context, session=session, api_sys=api_sys, model=adapter.model),
            on_autoprune=lambda api_result: lifecycle_operations.emit_autoprune_statuses(ctx=context, api_result=api_result),
            on_status_refresh=lambda: lifecycle_operations.refresh_agent_status(ctx=context),
        )

        if isinstance(conversation.session, ApiSession):
            adapter.live_model_label = lambda: conversation.selection.display_name or conversation.selection.model_id

        return adapter
