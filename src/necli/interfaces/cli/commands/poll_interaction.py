import asyncio

from necli.core.models.interaction import PollAnswer
from necli.core.ports.interaction import UserInteractionPort
from necli.interfaces.cli.ui.poll import run_poll_sync


class TerminalInteractionPort(UserInteractionPort):
    """Run poll requests using terminal interaction"""

    async def poll(self, *, request):
        """Collect terminal answers for the requested poll steps"""
        steps = [
            {"question": step.question, "options": list(step.options), "multiple": step.multiple}
            for step in request.steps
        ]
        # Telegram has its own injected TelegramPollInteraction service. The
        # terminal port must never depend on aiogram or call a global bridge.
        answers = await asyncio.to_thread(run_poll_sync, steps=steps)

        results = []

        for answer in answers:
            if isinstance(answer["answer"], str):
                selections = (answer["answer"],)
            else:
                selections = tuple(answer["answer"])

            results.append(PollAnswer(question=answer["question"], selections=selections))

        return tuple(results)
