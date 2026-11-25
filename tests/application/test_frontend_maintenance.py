import pytest

from necli.application.frontend.maintenance import FrontendMaintenanceService


class Session:
    """Provide the history fields used by compression source validation"""

    id = "session"
    messages = ["one", "two"]


class Compression:
    """Provide deterministic compressed history text"""

    def __init__(self, *, session):
        """Store the session whose history is projected"""
        self.session = session

    def build_compress_text(self, *, upto_index=None):
        """Return projected history text"""
        return "history"


def test_compression_source_rejects_stale_session():
    """Reject a captured source after the session identity changes"""
    service = FrontendMaintenanceService(
        session_service=None,
        recap_generator=None,
        compression_generator=None,
        compression_service=Compression,
        compression_prompt="prompt",
    )

    assert not service.source_is_current(
        session=Session(),
        session_id="other",
        tail_index=1,
        history_text="history",
    )
    assert service.source_is_current(
        session=Session(),
        session_id="session",
        tail_index=1,
        history_text="history",
    )


@pytest.mark.asyncio
async def test_compression_commit_uses_frontend_session_service():
    """Commit compression through the frontend session service interface"""

    class FrontendSessions:
        """Record committed compression arguments"""

        async def compress(self, *, agent_run, session, compressed_text, tail_index, model=""):
            """Return the forwarded compression operation"""
            return agent_run, session, compressed_text, tail_index, model

    service = FrontendMaintenanceService(
        session_service=FrontendSessions(),
        recap_generator=None,
        compression_generator=None,
        compression_service=Compression,
        compression_prompt="prompt",
    )
    session = Session()
    result = await service.commit_compression(
        agent_run="run",
        session=session,
        compressed_text="summary",
        tail_index=1,
        model="model",
    )

    assert result == ("run", session, "summary", 1, "model")
