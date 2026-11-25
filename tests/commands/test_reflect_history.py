import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands.definitions.session import reflect


@pytest.mark.parametrize("message_count, expected", [(0, False), (1, True)])
def test_reflect_requires_session_history(message_count, expected):
    """Request reflection only for a session with conversation history"""
    context = SimpleNamespace(session=SimpleNamespace(message_count=message_count))

    result = asyncio.run(reflect(context=context))

    assert result.do_reflect is expected
