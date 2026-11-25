from pathlib import Path

from necli.bootstrap.session import create_session_service


class FakePricing:
    """Provide deterministic model prices"""

    def get_price(self, *, model: str):
        """Return no price for the selected model"""
        return None


class FakeTokenCounter:
    """Provide deterministic token estimates"""

    def count(self, *, text: str, model: str) -> int:
        """Count characters as a deterministic test estimate"""
        return len(text)


def test_session_service_uses_explicit_pricing_and_token_counter(tmp_path: Path) -> None:
    """Exercise session save and restore through the JSON repository"""
    pricing = FakePricing()
    token_counter = FakeTokenCounter()
    service = create_session_service(root=tmp_path, pricing=pricing, token_counter=token_counter)
    session = service.create(working_dir=str(tmp_path))
    session.add_user_message(content="persist this")
    service.save(session=session)

    restored = service.load(session_id=session.id)

    assert restored is not None
    assert restored.id == session.id
    assert restored.token_counter is token_counter

