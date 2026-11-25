from types import SimpleNamespace

from necli.bootstrap.model_selection import default_model


def test_default_model_keeps_separate_run_settings(monkeypatch):
    monkeypatch.delenv("NECLI_MODEL", raising=False)
    first = SimpleNamespace(get=lambda *, key, default=None: "model-first")
    second = SimpleNamespace(get=lambda *, key, default=None: "model-second")
    assert default_model(settings=first) == "model-first"
    assert default_model(settings=second) == "model-second"


def test_environment_model_override_is_explicit_and_does_not_mutate_settings(monkeypatch):
    monkeypatch.setenv("NECLI_MODEL", "model-env")
    called = []
    settings = SimpleNamespace(get=lambda **kwargs: called.append(kwargs))
    assert default_model(settings=settings) == "model-env"
    assert called == []

