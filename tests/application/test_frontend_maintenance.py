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


@pytest.mark.parametrize(
    ("session_id", "tail_index", "history_text", "expected"),
    [
        ("other", 1, "history", False),
        ("session", 0, "history", False),
        ("session", -1, "history", False),
        ("session", 3, "history", False),
        ("session", 1, "stale history", False),
        ("session", 1, "history", True),
        ("session", 2, "history", True),
    ],
)
def test_compression_source_requires_matching_session_boundary_and_history(
    session_id, tail_index, history_text, expected
):
    """Accept only a captured source that still matches the session"""
    service = FrontendMaintenanceService(
        session_service=None,
        recap_generator=None,
        compression_generator=None,
        compression_service=Compression,
        compression_prompt="prompt",
    )

    assert service.source_is_current(
        session=Session(),
        session_id=session_id,
        tail_index=tail_index,
        history_text=history_text,
    ) is expected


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
