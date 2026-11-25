from types import SimpleNamespace

from necli.application.diagnostics import NullDiagnosticSink
from necli.application.skills.service import SkillService


def test_skill_activation_and_pending_messages_are_isolated_between_services():
    """Keep skill activation and pending messages isolated between services"""
    repository = SimpleNamespace(
        load=lambda **kwargs: SimpleNamespace(name=kwargs["name"], body="instructions")
    )
    formatter = SimpleNamespace(format_skill_activation=lambda **kwargs: kwargs["body"])
    first = SkillService(
        repository=repository, formatter=formatter, diagnostics=NullDiagnosticSink()
    )
    second = SkillService(
        repository=repository, formatter=formatter, diagnostics=NullDiagnosticSink()
    )
    first.activate(name="sample")
    assert first.is_active(name="sample")
    assert not second.is_active(name="sample")
    assert second.consume_messages() == []
    assert first.consume_messages() == ["instructions"]
    assert first.consume_messages() == []
    assert first.is_active(name="sample")
