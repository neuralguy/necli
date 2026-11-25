from necli.infrastructure.hooks.runtime import RuntimeHooks
from tests.agent.explicit_services import make_run


async def execute_context(
    *,
    context,
    request,
    session=None,
    delivery=None,
    continuation=None,
    working_round=None,
    background=False,
):
    """Execute a canonical request with the supplied test context and real engine"""
    run = make_run(
        context=context,
        conversation=context.conversation,
        session=session,
        delivery=delivery,
        continuation=continuation,
        working_round=working_round,
        background=background,
        hooks=RuntimeHooks(),
    )

    try:
        outcome = await run.execute(request=request)
        return outcome.text
    finally:
        run.runtime.background.close()
