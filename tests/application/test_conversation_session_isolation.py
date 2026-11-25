from necli.application.conversation import ApiSession


def test_explicit_sessions_keep_independent_messages():
    """Assert two explicit sessions hold independent message lists"""

    class _Gateway:
        """Satisfy the gateway contract without opening conversations"""

        def open(self, *, selection):
            """Return a no-op conversation for the supplied selection"""
            return selection

    first = ApiSession(provider_id="provider", model_id="one", gateway=_Gateway())
    second = ApiSession(provider_id="provider", model_id="two", gateway=_Gateway())

    first.add_user(content="first")
    second.add_user(content="second")

    assert first.messages[0].content == "first"
    assert second.messages[0].content == "second"
    assert first.messages is not second.messages
    assert first.provider_id == "provider"
    assert second.model_id == "two"
