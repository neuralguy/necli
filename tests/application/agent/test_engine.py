import asyncio
from types import SimpleNamespace

from necli.application.agent.engine import AgentEngine, PreparedAgentTurn
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import TurnResult, TurnState, UserRequest


class Lifecycle:
    """Record the discrete operations invoked by the main engine"""

    def __init__(self):
        """Initialize captured lifecycle operations"""
        self.events = []
        self.prepared = PreparedAgentTurn(profile=object(), catalog=object(), budget=object())
        self.finished = TurnResult(text="finished", state=TurnState.COMPLETED)
        self.cancelled = TurnResult(text="interrupted", state=TurnState.INTERRUPTED, interrupted=True)

    async def prepare(self, *, request):
        """Record request preparation and supply the exact loop contracts"""
        self.events.append(("prepare", request))
        return self.prepared

    def finish(self, *, request, outcome):
        """Record successful finalization and return the public result"""
        self.events.append(("finish", request, outcome))
        return self.finished

    def cancel(self):
        """Record interruption cleanup and return the interrupted result"""
        self.events.append(("cancel",))
        return self.cancelled


class Kernel:
    """Supply a scripted shared-kernel completion or cancellation"""

    def __init__(self, *, result):
        """Store the kernel result or exception"""
        self.result = result
        self.calls = []

    async def run(self, *, profile, catalog, budget):
        """Capture prepared contracts and produce the scripted kernel result"""
        self.calls.append((profile, catalog, budget))

        if isinstance(self.result, BaseException):
            raise self.result

        return self.result


def test_engine_finishes_shared_kernel_outcome():
    """Finalize the exact outcome returned by the single shared kernel invocation"""
    lifecycle = Lifecycle()
    outcome = SimpleNamespace(response="answer")
    kernel = Kernel(result=outcome)
    request = AgentRunRequest(request=UserRequest(text="hello"))
    result = asyncio.run(AgentEngine(loop=kernel, services=lifecycle).execute(request=request))
    assert result is lifecycle.finished
    assert lifecycle.events == [("prepare", request), ("finish", request, outcome)]
    assert kernel.calls == [
        (lifecycle.prepared.profile, lifecycle.prepared.catalog, lifecycle.prepared.budget)
    ]


def test_engine_cancellation_invokes_lifecycle_cleanup():
    """Finalize cancellation without running successful completion recording"""
    lifecycle = Lifecycle()
    kernel = Kernel(result=asyncio.CancelledError())
    request = AgentRunRequest(request=UserRequest(text="hello"))
    result = asyncio.run(AgentEngine(loop=kernel, services=lifecycle).execute(request=request))
    assert result is lifecycle.cancelled
    assert lifecycle.events == [("prepare", request), ("cancel",)]
    assert len(kernel.calls) == 1
